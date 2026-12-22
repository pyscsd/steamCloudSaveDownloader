from configparser import Error as ConfigError
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from filelock import Timeout
from pydantic import BaseModel, Field, StringConstraints, model_validator

from ..config import config_lock, read_config_file, replace_config_file
from ..err import err


router = APIRouter()

SINGLE_LINE = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[^\r\n\x00]*$")]
APP_ID = Annotated[int, Field(gt=0, le=2**32 - 1)]

OPTIONS = {
    "save_dir": ("General", "save_dir"),
    "rotation": ("Rotation", "rotation"),
    "log_level": ("Log", "log_level"),
    "mode": ("Target", "mode"),
    "app_ids": ("Target", "list"),
    "notify_if_no_change": ("Notifier", "notify_if_no_change"),
    "notifier": ("Notifier", "notifier"),
    "webhook": ("Notifier", "webhook"),
    "path": ("Notifier", "path"),
    "level": ("Notifier", "level"),
}


class SettingsForm(BaseModel, strict=True, extra="forbid"):
    save_dir: Annotated[SINGLE_LINE, StringConstraints(min_length=1)]
    rotation: Annotated[int, Field(gt=0)]
    log_level: int
    mode: Literal["", "include", "exclude"]
    app_ids: list[APP_ID]
    notify_if_no_change: bool
    notifier: Literal["", "discord", "script"]
    webhook: SINGLE_LINE
    path: SINGLE_LINE
    level: int

    @model_validator(mode="after")
    def validate_notifier(self):
        if self.notifier == "discord":
            try:
                url = urlsplit(self.webhook)
                valid = url.scheme in {"http", "https"} and url.hostname
            except ValueError:
                valid = False
            if not valid:
                raise ValueError("Enter an HTTP or HTTPS URL for the Discord webhook.")
        if self.notifier == "script" and not self.path:
            raise ValueError("Enter a path for the notification script.")
        return self


class ConfigSettings:
    def __init__(self, path: Path):
        self.path = path.resolve()
        self.lock = config_lock(self.path)

    def read(self):
        try:
            revision, parser, values = read_config_file(self.path)
        except (ConfigError, err, OSError, UnicodeError):
            raise HTTPException(409, "The configuration file could not be read.") from None

        form = {field: values[section][key] for field, (section, key) in OPTIONS.items()}
        if form["mode"] not in {"include", "exclude"}:
            form["mode"] = ""
        form["notifier"] = form["notifier"].lower()
        if form["notifier"] not in {"discord", "script"}:
            form["notifier"] = ""
        return revision, parser, form

    def save(self, settings: SettingsForm, revision: str):
        return self._save(settings.model_dump(), revision)

    def save_targets(self, mode: str, app_ids: list[int], revision: str):
        return self._save({"mode": mode, "app_ids": app_ids}, revision)

    def _save(self, submitted, revision: str):
        try:
            lock = self.lock.acquire()
        except (OSError, Timeout):
            raise HTTPException(409, "The configuration file could not be locked for editing.") from None
        with lock:
            current_revision, parser, current = self.read()
            if revision != current_revision:
                raise HTTPException(412, "The config changed since it was loaded. Reload the page before saving.")

            changed = False
            for field, value in submitted.items():
                if value == current[field]:
                    continue
                changed = True
                section, key = OPTIONS[field]
                if not parser.has_section(section):
                    parser.add_section(section)
                if field == "app_ids":
                    value = ", ".join(map(str, value))
                parser.set(section, key, str(value).replace("%", "%%"))

            if changed:
                try:
                    replace_config_file(self.path, parser)
                except (OSError, UnicodeError):
                    raise HTTPException(409, "The configuration file could not be saved. Check file and directory permissions.") from None
            return self.read()


def get_config_settings(request: Request) -> ConfigSettings:
    target = request.app.state.config_settings
    if target is None:
        raise HTTPException(403, "Start scsd-web with --config to edit a configuration file.")
    origin = request.headers.get("origin")
    host = request.url.netloc
    if origin is not None and origin not in {f"http://{host}", f"https://{host}"}:
        raise HTTPException(403, "Settings requests must come from the same site.")
    return target


@router.get("/settings")
def read_settings(response: Response, target: Annotated[ConfigSettings, Depends(get_config_settings)]):
    revision, _, values = target.read()
    response.headers["Cache-Control"] = "no-store"
    response.headers["ETag"] = revision
    return values


@router.put("/settings")
def save_settings(
    settings: SettingsForm,
    response: Response,
    target: Annotated[ConfigSettings, Depends(get_config_settings)],
    if_match: Annotated[str, Header()],
):
    revision, _, values = target.save(settings, if_match)
    response.headers["Cache-Control"] = "no-store"
    response.headers["ETag"] = revision
    return values
