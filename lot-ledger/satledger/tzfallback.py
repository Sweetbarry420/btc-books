"""Time zone lookup that also works on Windows without the `tzdata` package.

Python's zoneinfo reads the operating system's time zone database. macOS and
Linux ship one; Windows does not, so ZoneInfo("America/Chicago") fails there
unless `pip install tzdata` was run. To keep the app install-free, this module
falls back to a built-in copy of the US Central time rules (the app's default
zone, Twin Cities). Any other zone still needs the real database.

US Central rules (49 U.S.C. 6902 / 15 U.S.C. 260a):
  standard time UTC-6, daylight time UTC-5
  2007 on:   2nd Sunday in March 2:00 -> 1st Sunday in November 2:00
  1987-2006: 1st Sunday in April 2:00 -> last Sunday in October 2:00
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_STD, _DST = timedelta(hours=-6), timedelta(hours=-5)


def _nth_sunday(year: int, month: int, n: int) -> date:
    d = date(year, month, 1)
    d += timedelta(days=(6 - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_sunday(year: int, month: int) -> date:
    d = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() + 1) % 7)


def _dst_window_utc(year: int) -> tuple[datetime, datetime]:
    if year >= 2007:
        start, end = _nth_sunday(year, 3, 2), _nth_sunday(year, 11, 1)
    else:
        start, end = _nth_sunday(year, 4, 1), _last_sunday(year, 10)
    # 2:00 standard (UTC-6) = 08:00 UTC; 2:00 daylight (UTC-5) = 07:00 UTC
    s = datetime(start.year, start.month, start.day, 8, tzinfo=timezone.utc)
    e = datetime(end.year, end.month, end.day, 7, tzinfo=timezone.utc)
    return s, e


class USCentral(tzinfo):
    """America/Chicago from 1987 on, without a tz database."""

    def _offset_for_utc(self, utc: datetime) -> timedelta:
        s, e = _dst_window_utc(utc.year)
        return _DST if s <= utc < e else _STD

    def fromutc(self, dt: datetime) -> datetime:
        utc = dt.replace(tzinfo=timezone.utc)
        return (utc + self._offset_for_utc(utc)).replace(tzinfo=self)

    def utcoffset(self, dt):
        if dt is None:
            return _STD
        # dt is local wall time; guess with standard time, good except in the
        # repeated hour each November (only used for display here).
        return self._offset_for_utc((dt.replace(tzinfo=None) - _STD).replace(tzinfo=timezone.utc))

    def dst(self, dt):
        return self.utcoffset(dt) - _STD

    def tzname(self, dt):
        return "CDT" if self.dst(dt) else "CST"

    def __repr__(self):
        return "USCentral()"


def get_tz(name: str) -> tzinfo:
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        if name in ("America/Chicago", "US/Central", "CST6CDT"):
            return USCentral()
        raise ZoneInfoNotFoundError(
            f"time zone {name!r} not found. On Windows run: python -m pip install tzdata")
