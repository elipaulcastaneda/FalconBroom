"""Calendar recurrence calculations for automatic workflow schedules."""

import calendar
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


class CalendarError(ValueError):
    pass


def upcoming(spec: dict, after: datetime, count: int = 5) -> list[datetime]:
    try:
        zone = ZoneInfo(spec["timezone"])
        start = date.fromisoformat(spec["start_date"])
        local_time = time.fromisoformat(spec["time"])
        kind = spec["kind"]
        weekdays = spec.get("weekdays", [])
        day = spec.get("day")
    except (KeyError, TypeError, ValueError, ZoneInfoNotFoundError) as error:
        raise CalendarError("Choose a valid calendar date, time and IANA time zone.") from error
    if local_time.tzinfo is not None or local_time.second or local_time.microsecond:
        raise CalendarError("Choose a local time with minute precision.")
    if kind == "weekly":
        if not isinstance(weekdays, list) or not weekdays or any(type(d) is not int or d < 0 or d > 6 for d in weekdays):
            raise CalendarError("Choose at least one weekday.")
    elif kind == "monthly":
        if day != "last" and (type(day) is not int or not 1 <= day <= 31):
            raise CalendarError("Choose a day from 1 to 31 or the last day of the month.")
    else:
        raise CalendarError("Choose a supported calendar schedule.")
    if after.tzinfo is None or after.utcoffset() is None or not 1 <= count <= 10:
        raise CalendarError("Invalid calendar preview request.")

    current = max(start, after.astimezone(zone).date())
    results = []
    for _ in range(366 * 4):
        last_day = calendar.monthrange(current.year, current.month)[1]
        selected = current.weekday() in weekdays if kind == "weekly" else current.day == (last_day if day == "last" else day)
        if selected:
            local = datetime.combine(current, local_time, tzinfo=zone).replace(fold=0)
            utc = local.astimezone(timezone.utc)
            # A round trip rejects local wall times skipped by a DST transition.
            if utc.astimezone(zone).replace(tzinfo=None) == local.replace(tzinfo=None) and utc > after:
                results.append(utc)
                if len(results) == count:
                    return results
        try:
            current += timedelta(days=1)
        except OverflowError as error:
            raise CalendarError("Could not find upcoming calendar occurrences.") from error
    raise CalendarError("Could not find upcoming calendar occurrences.")
