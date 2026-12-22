import re
import sqlite3
from calendar import monthrange
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .db import DB_FILENAME, has_table


STEAM_TIME_ZONE = ZoneInfo("America/Los_Angeles")


def inactivity_cutoff(age: str, *, now: datetime | None = None) -> datetime:
    match = re.fullmatch(r"([1-9][0-9]*)([dwm])", age.strip().lower())
    if not match:
        raise ValueError("Enter a positive period such as 10d, 2w, or 3m.")

    now = (now or datetime.now(STEAM_TIME_ZONE)).astimezone(STEAM_TIME_ZONE)
    try:
        amount, unit = int(match[1]), match[2]
        if unit == "m":
            year, month = divmod(now.year * 12 + now.month - 1 - amount, 12)
            month += 1
            return now.replace(year=year, month=month, day=min(now.day, monthrange(year, month)[1]))
        return now - timedelta(days=amount if unit == "d" else amount * 7)
    except (ValueError, OverflowError) as exc:
        raise ValueError("The inactivity period is too large.") from exc


@dataclass(frozen=True)
class InactiveGame:
    app_id: int
    name: str
    last_save: str


@dataclass(frozen=True)
class ExclusionPlan:
    games: list[InactiveGame]
    mode: str
    app_ids: list[int]


def plan_exclusions(save_dir: str | Path, cutoff: datetime, mode: str, app_ids: list[int]) -> ExclusionPlan:
    database = Path(save_dir).resolve() / DB_FILENAME
    rows = []
    if database.is_file():
        with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as connection:
            if has_table(connection, "GAMES"):
                # Missing files or timestamps cannot establish inactivity. The DB stores
                # Steam's Pacific wall time, so compare it with a cutoff in that same zone.
                rows = connection.execute(
                    """SELECT g.app_id, g.game_name, MAX(v.time)
                       FROM GAMES AS g
                       JOIN FILES AS f ON f.app_id = g.app_id
                       LEFT JOIN VERSION AS v ON v.file_id = f.file_id
                       GROUP BY g.app_id
                       HAVING COUNT(*) = COUNT(julianday(v.time))
                          AND COUNT(DISTINCT f.file_id) =
                              COUNT(DISTINCT CASE WHEN v.version_num = 0 THEN f.file_id END)
                          AND MAX(julianday(v.time)) < julianday(?)
                       ORDER BY g.game_name COLLATE NOCASE, g.app_id""",
                    (cutoff.astimezone(STEAM_TIME_ZONE).replace(tzinfo=None).isoformat(" "),),
                ).fetchall()

    listed = set(app_ids)
    if mode == "include":
        games = [InactiveGame(*row) for row in rows if row[0] in listed]
        inactive = {game.app_id for game in games}
        return ExclusionPlan(games, "include", [app_id for app_id in app_ids if app_id not in inactive])

    if mode != "exclude":
        app_ids, listed = [], set()
    games = [InactiveGame(*row) for row in rows if row[0] not in listed]
    return ExclusionPlan(games, "exclude", [*app_ids, *(game.app_id for game in games)])
