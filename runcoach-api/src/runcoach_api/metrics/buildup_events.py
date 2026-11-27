"""The race and episode windows of one build-up (F041 reference section 6).

Pure: imports neither the store nor the configuration nor the web layer. Rows are read by key, so
a ``sqlite3.Row`` and a plain dict are interchangeable; a date field may be a ``datetime.date`` or
its ``YYYY-MM-DD`` text.

- ``window_end(peak, next_start)``: the last day an ended build-up's races and endings are read, the
  earlier of peak + 28 days and the day before the next build-up's start (no next start: peak + 28).
  The route reads an ongoing build-up's to today (its ``through``) instead.
- ``races(rows, start, end)``: race-tagged running sessions whose local date is in start..end, each
  with its date, name, distance, duration, average HR and ``effort`` (``metrics.real_effort``).
- ``ended_by(episodes, peak, end)``: every episode whose ``first_day`` is in peak..end (two body
  sites on one day are two entries), with its cause and body site.
- ``during(episodes, start, peak)``: every episode whose ``first_day`` is in start..peak - 1.

An episode or race after the next build-up's start falls outside this build-up's ``end`` and inside
the next one's window, so it belongs to that build-up only.
"""

from __future__ import annotations

import datetime
from collections.abc import Iterable, Mapping

from runcoach_api.metrics.real_effort import effort

WINDOW_AFTER_PEAK_DAYS = 28


def _day(value: object) -> datetime.date:
    if isinstance(value, datetime.datetime):
        raise TypeError(f"expected a local date, got a datetime {value!r}")
    if isinstance(value, datetime.date):
        return value
    if isinstance(value, str):
        return datetime.date.fromisoformat(value)
    raise TypeError(f"expected a local date, got {value!r}")


def window_end(peak: datetime.date, next_start: datetime.date | None) -> datetime.date:
    """The earlier of peak + 28 days and the day before ``next_start`` (None: peak + 28)."""
    end = peak + datetime.timedelta(days=WINDOW_AFTER_PEAK_DAYS)
    if next_start is not None:
        end = min(end, next_start - datetime.timedelta(days=1))
    return end


def races(rows: Iterable[Mapping], start: datetime.date, end: datetime.date) -> list[dict]:
    """The race rows whose ``local_date`` is in start..end, by date (input order within a day)."""
    listed = []
    for row in rows:
        day = _day(row["local_date"])
        if start <= day <= end:
            listed.append(
                {
                    "date": day,
                    "name": row["name"],
                    "distance_m": row["distance_m"],
                    "duration_s": row["duration_s"],
                    "avg_heart_rate": row["avg_heart_rate"],
                    "effort": effort(row["hr_source"], row["avg_heart_rate"], row["threshold_hr_bpm"]),
                }
            )
    return sorted(listed, key=lambda race: race["date"])


def _entry(episode: Mapping, day: datetime.date) -> dict:
    return {
        "episode_id": episode["episode_id"],
        "first_day": day,
        "cause": episode["cause"],
        "body_site": episode["body_site"],
    }


def _episodes_in(episodes: Iterable[Mapping], first: datetime.date, last: datetime.date) -> list[dict]:
    entries = []
    for episode in episodes:
        day = _day(episode["first_day"])
        if first <= day <= last:
            entries.append(_entry(episode, day))
    return sorted(entries, key=lambda entry: entry["first_day"])


def ended_by(episodes: Iterable[Mapping], peak: datetime.date, end: datetime.date) -> list[dict]:
    """Every episode whose ``first_day`` is in peak..end, by ``first_day`` (input order within a day)."""
    return _episodes_in(episodes, peak, end)


def during(episodes: Iterable[Mapping], start: datetime.date, peak: datetime.date) -> list[dict]:
    """Every episode whose ``first_day`` is in start..peak - 1, by ``first_day``."""
    return _episodes_in(episodes, start, peak - datetime.timedelta(days=1))
