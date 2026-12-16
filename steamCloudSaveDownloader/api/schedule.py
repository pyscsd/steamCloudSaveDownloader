import os
from datetime import UTC, datetime
from functools import lru_cache

from croniter import croniter
from dateutil.tz import gettz


_RECURRING_ALIASES = {
    "@annually", "@yearly", "@monthly", "@weekly", "@daily", "@midnight", "@hourly",
}


def next_scheduled_run() -> datetime | None:
    schedule = os.getenv("CRON_VAR", "").strip()
    if schedule not in _RECURRING_ALIASES and len(schedule.split()) != 5:
        return None

    minute = datetime.now(UTC).replace(second=0, microsecond=0)
    return _next_run_after(schedule, minute, os.getenv("TZ"))


@lru_cache(maxsize=16)
def _next_run_after(schedule: str, minute: datetime, timezone: str | None) -> datetime | None:
    try:
        local_minute = minute.astimezone(gettz(timezone))
        runs = croniter(schedule, local_minute)
        while True:
            candidate = runs.get_next(datetime)
            # BusyBox skips times that do not exist during a daylight-saving jump.
            if croniter.match(schedule, candidate.replace(tzinfo=None)):
                return candidate.astimezone(UTC)
    except (ValueError, OSError, OverflowError):
        return None
