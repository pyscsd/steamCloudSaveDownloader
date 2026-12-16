import codecs
import locale
import os
import re
import stat
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel


router = APIRouter(tags=["Logs"])
LOG_NAME = re.compile(r"scsd\.log(?:\.[0-9]+)?")
LOG_CHUNK_SIZE = 256 * 1024
LOG_OPEN_FLAGS = (
    os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
)


class LogChunk(BaseModel):
    text: str
    file_id: str
    offset: int
    reset: bool
    more: bool


@router.get("/logs")
def list_logs(request: Request, response: Response) -> list[str]:
    response.headers["Cache-Control"] = "no-store"
    try:
        with os.scandir(request.app.state.save_dir) as entries:
            names = [entry.name for entry in entries
                     if LOG_NAME.fullmatch(entry.name) and entry.is_file(follow_symlinks=False)]
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise HTTPException(status_code=503, detail="Log directory is unavailable") from exc
    return sorted(names, key=lambda name: -1 if name == "scsd.log" else int(name.rsplit(".", 1)[1]))


@router.get("/logs/{filename}")
def read_log(
    filename: str,
    request: Request,
    response: Response,
    offset: Annotated[int, Query(ge=0)] = 0,
    file_id: Annotated[str | None, Query(max_length=100)] = None,
) -> LogChunk:
    if not LOG_NAME.fullmatch(filename):
        raise HTTPException(status_code=404, detail="Log file is unavailable")

    path = request.app.state.save_dir / filename
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise FileNotFoundError
        with os.fdopen(os.open(path, LOG_OPEN_FLAGS), "rb") as log:
            info = os.fstat(log.fileno())
            if not stat.S_ISREG(info.st_mode) or not os.path.samestat(info, path.lstat()):
                raise FileNotFoundError
            identity = f"{info.st_dev:x}:{info.st_ino:x}"
            reset = identity != file_id or offset > info.st_size
            start = 0 if reset else offset
            log.seek(start)
            data = log.read(LOG_CHUNK_SIZE)
    except OSError as exc:
        raise HTTPException(status_code=404, detail="Log file is unavailable") from exc

    # Leave an incomplete character at the read boundary for the next request.
    decoder = codecs.getincrementaldecoder(locale.getpreferredencoding(False))(errors="replace")
    content = decoder.decode(data)
    pending, _ = decoder.getstate()
    response.headers["Cache-Control"] = "no-store"
    return LogChunk(
        text=content,
        file_id=identity,
        offset=start + len(data) - len(pending),
        reset=reset,
        more=len(data) == LOG_CHUNK_SIZE,
    )
