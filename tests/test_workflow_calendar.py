from datetime import datetime, timezone

import pytest

from fbroom import workflow_calendar


def utc(value):
    return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)


def test_weekdays_respect_daylight_saving_gap_and_fold():
    spec = {"timezone": "America/New_York", "start_date": "2026-03-01", "time": "02:30",
            "kind": "weekly", "weekdays": [6]}
    results = workflow_calendar.upcoming(spec, utc("2026-03-07T00:00"), 2)
    assert results == [utc("2026-03-15T06:30"), utc("2026-03-22T06:30")]
    spec["time"] = "01:30"
    results = workflow_calendar.upcoming(spec, utc("2026-10-31T00:00"), 2)
    assert results == [utc("2026-11-01T05:30"), utc("2026-11-08T06:30")]
    assert workflow_calendar.upcoming(spec, utc("2026-11-01T05:45"), 1) == [utc("2026-11-08T06:30")]


def test_monthly_last_day_and_missing_day():
    spec = {"timezone": "UTC", "start_date": "2026-01-01", "time": "09:00",
            "kind": "monthly", "day": "last"}
    assert workflow_calendar.upcoming(spec, utc("2026-01-31T10:00"), 2) == [
        utc("2026-02-28T09:00"), utc("2026-03-31T09:00")]
    spec["day"] = 31
    assert workflow_calendar.upcoming(spec, utc("2026-01-31T10:00"), 2) == [
        utc("2026-03-31T09:00"), utc("2026-05-31T09:00")]


@pytest.mark.parametrize("changes", [
    {"timezone": "Not/AZone"}, {"weekdays": []}, {"time": "02:30:01"}, {"start_date": "9999-12-31"},
])
def test_invalid_calendar_rejected(changes):
    spec = {"timezone": "UTC", "start_date": "2026-01-01", "time": "09:00",
            "kind": "weekly", "weekdays": [0]}
    with pytest.raises(workflow_calendar.CalendarError):
        workflow_calendar.upcoming({**spec, **changes}, utc("2026-01-01T00:00"))
