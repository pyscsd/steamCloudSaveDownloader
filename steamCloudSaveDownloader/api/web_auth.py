import base64
import binascii
import json
import logging
import os
import secrets
from hashlib import scrypt, sha256
from pathlib import Path
from tempfile import mkstemp
from threading import Lock
from time import monotonic

from anyio import create_task_group, sleep, to_thread
from fastapi import APIRouter, HTTPException, Request
from filelock import FileLock, Timeout
from starlette.datastructures import MutableHeaders
from starlette.requests import HTTPConnection
from starlette.responses import FileResponse, JSONResponse, RedirectResponse

from .origin import matches_origin, target_origin


COOKIE = "scsd_web_session"
SESSION_SECONDS = 12 * 60 * 60
MIN_PASSWORD = 6
MAX_PASSWORD = 256
HASH_SCHEME = "scrypt-65536-8-2"
NO_STORE = {"Cache-Control": "no-store"}
PUBLIC_ASSETS = {
    "/assets/styles.css", "/assets/favicon.jpg", "/assets/js/auth.js", "/assets/js/theme.js", "/assets/js/dom.js",
}
router = APIRouter(include_in_schema=False)


def auth_file(save_dir, config_path: Path | None) -> Path:
    path = Path(save_dir).resolve() / ".scsd-web-auth.json"
    if config_path is not None:
        legacy_path = config_path.resolve().with_name(path.name)
        if legacy_path != path and not path.exists():
            try:
                legacy_path.stat()
            except FileNotFoundError:
                return path
            legacy = WebAuth(legacy_path)
            current = WebAuth(path)
            with legacy.file_lock:
                state = legacy.read()
                if state:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    with current.file_lock:
                        if not current.read():
                            current.write(state)
                            try:
                                legacy_path.unlink(missing_ok=True)
                            except OSError:
                                logging.getLogger(__name__).warning(
                                    "Could not remove the legacy web authentication file at %s", legacy_path,
                                )
    return path


def _digest(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def _derive(password: str, salt: bytes) -> str:
    # OWASP's 64 MiB scrypt configuration.
    return scrypt(password.encode(), salt=salt, n=2**16, r=8, p=2, maxmem=80 * 1024**2, dklen=32).hex()


class WebAuth:
    def __init__(self, path: Path):
        self.path = path
        self.file_lock = FileLock(f"{path}.lock", timeout=5)
        self.verification = Lock()
        self.session_lock = Lock()
        self.failures: dict[str, tuple[int, float]] = {}
        self.sessions: dict[str, tuple[float, str]] = {}

    def read(self) -> dict:
        try:
            with self.path.open() as file:
                state = json.load(file)
        except FileNotFoundError:
            return {}
        if not isinstance(state, dict) or not isinstance(state.get("password_hash"), str) or not state["password_hash"]:
            raise ValueError("Invalid web authentication state")
        return state

    def write(self, state: dict) -> None:
        fd, name = mkstemp(dir=self.path.parent, prefix=".scsd-web-auth-")
        temporary = Path(name)
        try:
            with os.fdopen(fd, "w") as file:
                json.dump(state, file)
                file.flush()
                os.fsync(file.fileno())
            temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)

    def set_password(self, password: str) -> str:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.file_lock:
            if self.read().get("password_hash"):
                raise HTTPException(409, "The web password is already configured.")
            salt = secrets.token_bytes(16)
            stored = f"{HASH_SCHEME}:{salt.hex()}:{_derive(password, salt)}"
            self.write({"password_hash": stored})
            return stored

    def verify(self, password: str, stored: str, client: str) -> bool:
        if not 1 <= len(password) <= MAX_PASSWORD:
            return False
        if not self.verification.acquire(blocking=False):
            raise HTTPException(429, "A password check is already in progress. Try again shortly.")
        try:
            now = monotonic()
            self.failures = {key: attempt for key, attempt in self.failures.items() if attempt[1] > now}
            count, deadline = self.failures.get(client, (0, now + 60))
            if count >= 5:
                raise HTTPException(429, "Too many password attempts. Try again shortly.")
            method, salt, expected = stored.split(":")
            if method != HASH_SCHEME:
                raise ValueError("Unknown password hash format")
            if secrets.compare_digest(_derive(password, bytes.fromhex(salt)), expected):
                self.failures.pop(client, None)
                return True
            if client not in self.failures and len(self.failures) >= 256:
                self.failures.pop(next(iter(self.failures)))
            self.failures[client] = (count + 1, deadline)
            return False
        finally:
            self.verification.release()

    def issue_session(self, stored: str) -> str:
        token = secrets.token_urlsafe(32)
        with self.session_lock:
            now = monotonic()
            self.sessions = {key: value for key, value in self.sessions.items() if value[0] > now}
            if len(self.sessions) >= 128:
                self.sessions.pop(next(iter(self.sessions)))
            self.sessions[_digest(token)] = (now + SESSION_SECONDS, stored)
        return token

    def valid_session(self, token: str, stored: str | None) -> bool:
        if not stored or len(token) != 43:
            return False
        with self.session_lock:
            session = self.sessions.get(_digest(token))
            return bool(session and session[0] > monotonic() and session[1] == stored)

    def revoke(self, token: str) -> None:
        with self.session_lock:
            self.sessions.pop(_digest(token), None)


def _basic_password(header: str) -> str | None:
    scheme, _, credentials = header.partition(" ")
    if scheme.lower() != "basic" or len(credentials) > 1500:
        return None
    try:
        value = base64.b64decode(credentials, validate=True).decode()
    except (binascii.Error, ValueError):
        return None
    return value[1:] if value.startswith(":") else None


class RequireWebAuth:
    def __init__(self, app, auth: WebAuth):
        self.app = app
        self.auth = auth

    async def __call__(self, scope, receive, send):
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        connection = HTTPConnection(scope)
        path = scope["path"].removeprefix(scope.get("root_path", ""))
        async def send_no_store(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "no-store"
            await send(message)

        send_http = send if path.startswith("/assets/") else send_no_store
        if scope["type"] == "http" and (
            path in {"/login", "/setup"} and scope["method"] in {"GET", "HEAD", "POST"}
            or path in PUBLIC_ASSETS and scope["method"] in {"GET", "HEAD"}
        ):
            await self.app(scope, receive, send_http)
            return
        try:
            stored = self.auth.read().get("password_hash")
            token = connection.cookies.get(COOKIE, "")
            session = self.auth.valid_session(token, stored)
            basic = False
            if scope["type"] == "http" and not session and stored and path.startswith("/api/"):
                password = _basic_password(connection.headers.get("authorization", ""))
                if password is not None:
                    client = connection.client.host if connection.client else ""
                    basic = await to_thread.run_sync(self.auth.verify, password, stored, client)
        except HTTPException as exc:
            await JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=NO_STORE)(scope, receive, send)
            return
        except (OSError, ValueError):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
                return
            await JSONResponse(
                {"detail": "Web authentication is unavailable."}, status_code=503, headers=NO_STORE,
            )(scope, receive, send)
            return

        if scope["type"] == "websocket":
            if session:
                await self._watch_socket(scope, receive, send, token)
            else:
                await send({"type": "websocket.close", "code": 1008})
            return
        if session or basic:
            if (scope["method"] not in {"GET", "HEAD", "OPTIONS"}
                    and not matches_origin(connection, allow_missing=not session)):
                await JSONResponse(
                    {"detail": "Requests must come from the same site."}, status_code=403, headers=NO_STORE,
                )(scope, receive, send)
                return
            await self.app(scope, receive, send_http)
            return
        if not path.startswith("/api/") and scope["method"] in {"GET", "HEAD"}:
            page = "login" if stored else "setup"
            response = RedirectResponse(f"{scope.get('root_path', '')}/{page}", status_code=303, headers=NO_STORE)
        else:
            headers = {**NO_STORE, "X-SCSD-Web-Auth": "required"}
            if stored and ("sec-fetch-mode" not in connection.headers or "authorization" in connection.headers):
                headers["WWW-Authenticate"] = 'Basic realm="scsd", charset="UTF-8"'
            response = JSONResponse({"detail": "Web login required."}, status_code=401, headers=headers)
        await response(scope, receive, send)

    async def _watch_socket(self, scope, receive, send, token: str):
        async with create_task_group() as tasks:
            async def watch():
                while True:
                    await sleep(1)
                    try:
                        valid = self.auth.valid_session(token, self.auth.read().get("password_hash"))
                    except (OSError, ValueError):
                        valid = False
                    if not valid:
                        await send({"type": "websocket.close", "code": 1008, "reason": "Web login required."})
                        tasks.cancel_scope.cancel()
                        return

            tasks.start_soon(watch)
            await self.app(scope, receive, send)
            tasks.cancel_scope.cancel()


def _page(request: Request, name: str):
    auth = request.app.state.web_auth
    try:
        stored = auth.read().get("password_hash")
    except (OSError, ValueError):
        return JSONResponse({"detail": "Web authentication is unavailable."}, status_code=503, headers=NO_STORE)
    if auth.valid_session(request.cookies.get(COOKIE, ""), stored):
        return RedirectResponse("./", status_code=303, headers=NO_STORE)
    if bool(stored) != (name == "login"):
        return RedirectResponse("./login" if stored else "./setup", status_code=303, headers=NO_STORE)
    return FileResponse(Path(__file__).with_name("static") / f"{name}.html", headers={
        **NO_STORE, "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    })


@router.get("/login")
def login_page(request: Request):
    return _page(request, "login")


@router.get("/setup")
def setup_page(request: Request):
    return _page(request, "setup")


async def _credentials(request: Request):
    auth = request.app.state.web_auth
    if not matches_origin(request):
        raise HTTPException(
            403, "Requests must come from the same site. If you use a reverse proxy, set SCSD_WEB_PUBLIC_URL "
            "to the address you open in your browser and restart scsd-web.",
        )
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
        raise HTTPException(415, "Expected JSON credentials.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 8192:
            raise HTTPException(413, "The sign-in request is too large.")
        body.extend(chunk)
    try:
        values = json.loads(body)
        password = values["password"]
        if not isinstance(password, str) or not 1 <= len(password) <= MAX_PASSWORD:
            raise ValueError
        password.encode()
    except (KeyError, TypeError, ValueError):
        raise HTTPException(422, "Enter a valid password.") from None
    return auth, password


def _sign_in(request: Request, auth: WebAuth, stored: str):
    response = JSONResponse({"authenticated": True}, headers=NO_STORE)
    response.set_cookie(
        COOKIE, auth.issue_session(stored), max_age=SESSION_SECONDS, path=request.scope.get("root_path") or "/",
        httponly=True, secure=target_origin(request).startswith("https://"), samesite="strict",
    )
    return response


@router.post("/login")
async def login(request: Request):
    auth, password = await _credentials(request)
    try:
        stored = auth.read().get("password_hash")
        if not stored:
            raise HTTPException(409, "Set the initial web password first.")
        client = request.client.host if request.client else ""
        if not await to_thread.run_sync(auth.verify, password, stored, client):
            raise HTTPException(401, "Incorrect password.")
    except (OSError, ValueError):
        raise HTTPException(503, "Web authentication is unavailable.") from None
    return _sign_in(request, auth, stored)


@router.post("/setup")
async def setup(request: Request):
    auth, password = await _credentials(request)
    if len(password) < MIN_PASSWORD:
        raise HTTPException(422, f"Use a password of at least {MIN_PASSWORD} characters.")
    try:
        stored = await to_thread.run_sync(auth.set_password, password)
    except (OSError, ValueError, Timeout):
        raise HTTPException(503, "Could not save the web password.") from None
    return _sign_in(request, auth, stored)


@router.post("/logout")
def logout(request: Request):
    request.app.state.web_auth.revoke(request.cookies.get(COOKIE, ""))
    response = RedirectResponse("./login", status_code=303, headers=NO_STORE)
    response.delete_cookie(
        COOKIE, path=request.scope.get("root_path") or "/", secure=target_origin(request).startswith("https://"),
    )
    return response
