from pathlib import Path
from pickle import UnpicklingError
import re
from threading import Lock
from time import monotonic
from typing import Annotated, Literal

from anyio import to_thread
from fastapi import APIRouter, HTTPException, Request, Response
from filelock import Timeout as LockTimeout
from pydantic import BaseModel, Field, SecretStr, ValidationError
from requests.exceptions import ConnectionError, Timeout

from ..auth import auth
from ..config import Defaults
from ..err import err, err_enum
from ..ipc import is_running


router = APIRouter(tags=["Status"])
CACHE_SECONDS = 30
STEAM_REQUEST_TIMEOUT = 10
MAX_LOGIN_BODY = 8192

SessionState = Literal["not_logged_in", "expired", "refreshed", "signed_in", "unavailable", "skipped"]


class LoginForm(BaseModel, strict=True, extra="forbid"):
    username: Annotated[SecretStr, Field(min_length=1, max_length=128)]
    password: Annotated[SecretStr, Field(min_length=1, max_length=512)]
    code: Annotated[SecretStr, Field(min_length=5, max_length=5)]
    allow_insecure: bool = False


def _login_error(status: int, detail: str) -> HTTPException:
    return HTTPException(status_code=status, detail=detail, headers={"Cache-Control": "no-store"})


def _session_revision(path: Path) -> tuple[int, int, int, int]:
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size


class SessionStatus:
    def __init__(self, save_dir: Path, two_factor_method: str = Defaults["General"]["2fa"][1]):
        self._save_dir = save_dir
        self._two_factor_method = two_factor_method
        self._lock = Lock()
        self._cached: tuple[tuple[int, int, int, int], float, SessionState] | None = None

    def check(self) -> SessionState:
        login = auth(self._save_dir, self._two_factor_method)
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

    def sign_in(self, credentials: LoginForm) -> SessionState:
        if not self._lock.acquire(blocking=False):
            raise _login_error(409, "Another Steam session operation is in progress. Try again shortly.")
        try:
            if is_running(self._save_dir):
                raise _login_error(409, "Wait for scsd to finish before signing in again.")

            login = auth(self._save_dir, self._two_factor_method)
            try:
                login.sign_in(
                    credentials.username.get_secret_value().strip(),
                    credentials.password.get_secret_value(),
                    credentials.code.get_secret_value(),
                    timeout=STEAM_REQUEST_TIMEOUT,
                )
                revision = _session_revision(Path(login.get_session_path()))
            except err as exc:
                if isinstance(exc.__cause__, (ConnectionError, Timeout)):
                    raise _login_error(502, "Steam could not be reached. Try again shortly.") from None
                raise _login_error(401, "Steam sign-in failed. Check your account name, password, and 2FA code.") from None
            except LockTimeout:
                raise _login_error(409, "The Steam session is in use. Try again shortly.") from None
            except OSError:
                raise _login_error(503, "Could not save the Steam session.") from None

            self._cached = revision, monotonic() + CACHE_SECONDS, "signed_in"
            return "signed_in"
        finally:
            self._lock.release()

    @staticmethod
    def _refresh(login: auth) -> SessionState:
        try:
            login.refresh_session(timeout=STEAM_REQUEST_TIMEOUT)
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


@router.post("/steam-login")
async def steam_login(request: Request, response: Response) -> dict[str, SessionState]:
    host = request.url.netloc
    origin = request.headers.get("origin")
    if origin not in {f"http://{host}", f"https://{host}"}:
        raise _login_error(403, "Sign-in requests must come from the same site.")
    if request.headers.get("content-type", "").split(";", 1)[0].lower() != "application/json":
        raise _login_error(415, "Sign-in requests must use JSON.")

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_LOGIN_BODY:
            raise _login_error(413, "The sign-in request is too large.")
        body.extend(chunk)
    try:
        credentials = LoginForm.model_validate_json(body)
    except ValidationError:
        raise _login_error(422, "Enter your Steam account name, password, and five-character 2FA code.") from None
    if not credentials.username.get_secret_value().strip() or not re.fullmatch(
        r"[A-Za-z0-9]{5}", credentials.code.get_secret_value()
    ):
        raise _login_error(422, "Enter your Steam account name, password, and five-character 2FA code.")
    # The browser's Origin reflects its connection to the proxy, even if the upstream uses HTTP.
    if origin == f"http://{host}" and not credentials.allow_insecure:
        raise _login_error(403, "Confirm the unencrypted connection warning before signing in over HTTP.")

    response.headers["Cache-Control"] = "no-store"
    return {"status": await to_thread.run_sync(request.app.state.session_status.sign_in, credentials)}
