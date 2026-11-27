"""Training build-ups found on the load chart's daily CTL (F041 reference section 2, rules 1-4).

**Pure, by design**, on the pattern of ``metrics/load_chart.py`` and ``metrics/response_weeks.py``:
it imports neither ``config`` nor ``db`` nor ``fastapi`` and reads no clock. The route builds the
chart, drops its provisional span, resolves the athlete's local today and hands the days here; the
suites drive it with hand-built series.

**Input.** ``days`` is a sequence of ``(date, ctl)`` pairs, oldest first, one per local day, from
the first day after the chart's provisional span. Days after ``today`` are ignored. With no day
left, nothing is found and ``history_provisional`` is true (the route serves false when the chart
holds no day at all).

**The rules** (every edge an exact compare on the stored floats, no rounding):

1. *Rise.* The trough is the lowest CTL since the search began (ties: the later day); it never
   resets before a build-up qualifies, so a dip before the climb stays inside. A build-up
   qualifies on the first day CTL >= trough + ``RISE_TO_QUALIFY``; its start is the trough's day.
2. *Peak and fall.* The peak is the highest CTL since qualifying (ties: the later day). A fall is
   confirmed on the first day CTL <= peak - ``FALL_TO_CONFIRM``.
3. *Regain.* If CTL comes back to the peak's value on or before peak + ``REGAIN_DAYS``, the fall
   is void and the build-up continues (the regain day is at least the peak, so the peak moves
   to it). If not, the build-up ends at the peak and the next trough search runs from the
   confirmation day on; a search begun then is discarded when the fall is regained, which is why
   the regain window is read ahead before any next search starts.
4. *Ongoing.* A build-up with no confirmed fall, or with a confirmed fall, no regain and today on
   or before peak + ``REGAIN_DAYS``, is ongoing: ``through`` is today and ``ctl_today`` the CTL of
   the last day on or before today. No next search runs while one is ongoing, so at most one
   build-up is ongoing, and it is the last.

5. *Rebuild cut* (applied after rules 1-4, which never read ``episodes``). Each episode is a
   mapping with ``episode_id``, ``rebuild_start`` and ``back_to_normal`` (a ``date``, ISO text,
   or None). An episode with both days acts on a build-up only when its ``rebuild_start`` is
   before that build-up's peak (an injury after a peak never cuts or removes that build-up):

   - ``start < back_to_normal < peak``: the start moves to ``back_to_normal``, ``ctl_start`` is
     read that day and ``cut_by`` is the episode id; of several, the latest ``back_to_normal``
     cuts. The build-up is served even if its rise is now under ``RISE_TO_QUALIFY``;
   - ``rebuild_start <= start`` and ``back_to_normal >= peak``: the build-up lies wholly in the
     rebuild and is not served;
   - ``back_to_normal <= start``, or ``rebuild_start > start`` with ``back_to_normal >= peak``:
     nothing is cut.

   An episode with ``rebuild_start`` and no ``back_to_normal`` cuts nothing; the first served
   build-up whose peak is after its ``rebuild_start`` carries ``rebuild_end_not_recorded``.
   An episode with no ``rebuild_start`` does nothing here.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from typing import Any

RISE_TO_QUALIFY = 10.0
FALL_TO_CONFIRM = 5.0
REGAIN_DAYS = 21


@dataclass(frozen=True)
class FoundBuildUp:
    """One build-up: its start (trough, or the cut day) and peak days with their CTL, the ongoing
    fields, and the rebuild cut's ``cut_by`` (episode id) and ``rebuild_end_not_recorded``."""

    start: date
    peak: date
    ctl_start: float
    ctl_peak: float
    ongoing: bool
    through: date | None
    ctl_today: float | None
    cut_by: Any = None
    rebuild_end_not_recorded: bool = False


@dataclass(frozen=True)
class Finding:
    """The build-ups oldest first, and whether the history lies wholly in the provisional span."""

    buildups: tuple[FoundBuildUp, ...]
    history_provisional: bool


def find(
    days: Sequence[tuple[date, float]],
    today: date,
    episodes: Sequence[Any] = (),
) -> Finding:
    """Find the build-ups in ``days`` by reference section 2 rules 1-4 (module docstring)."""
    series = [(d, c) for d, c in days if d <= today]
    if not series:
        return Finding(buildups=(), history_provisional=True)

    n = len(series)
    found: list[FoundBuildUp] = []
    search_from = 0

    while search_from < n:
        # Rule 1: the trough since the search began, never reset; qualify at +10.0.
        trough = search_from
        qualified: int | None = None
        for j in range(search_from, n):
            ctl = series[j][1]
            if ctl <= series[trough][1]:
                trough = j
            elif ctl >= series[trough][1] + RISE_TO_QUALIFY:
                qualified = j
                break
        if qualified is None:
            break

        # Rules 2 to 4: track the peak, confirm a fall, read the regain window ahead.
        peak = qualified
        next_search: int | None = None
        j = qualified + 1
        while j < n:
            ctl = series[j][1]
            peak_ctl = series[peak][1]
            if ctl >= peak_ctl:
                peak = j
                j += 1
                continue
            if ctl <= peak_ctl - FALL_TO_CONFIRM:
                limit = series[peak][0] + timedelta(days=REGAIN_DAYS)
                regain = next(
                    (k for k in range(j + 1, n) if series[k][0] <= limit and series[k][1] >= peak_ctl),
                    None,
                )
                if regain is not None:
                    j = regain
                    continue
                if today > limit:
                    next_search = j
                # Else ongoing: the window is still open on the last day.
                break
            j += 1

        if next_search is None:
            found.append(_build_up(series, trough, peak, today, ongoing=True))
            break
        found.append(_build_up(series, trough, peak, today, ongoing=False))
        search_from = next_search

    return Finding(buildups=_cut(found, series, episodes), history_provisional=False)


def _as_date(value: Any) -> date | None:
    if value is None or isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def _cut(
    found: list[FoundBuildUp], series: list[tuple[date, float]], episodes: Sequence[Any]
) -> tuple[FoundBuildUp, ...]:
    """Apply rule 5 (module docstring) to the build-ups of rules 1-4."""
    eps = [
        (ep["episode_id"], _as_date(ep.get("rebuild_start")), _as_date(ep.get("back_to_normal")))
        for ep in episodes
    ]
    ctl_on = dict(series)

    served: list[FoundBuildUp] = []
    for b in found:
        removed = False
        cut: tuple[date, Any] | None = None
        for episode_id, rebuild_start, back_to_normal in eps:
            if rebuild_start is None or back_to_normal is None or not rebuild_start < b.peak:
                continue
            if b.start < back_to_normal < b.peak:
                if cut is None or back_to_normal > cut[0]:
                    cut = (back_to_normal, episode_id)
            elif rebuild_start <= b.start and back_to_normal >= b.peak:
                removed = True
        if removed:
            continue
        if cut is not None:
            b = replace(b, start=cut[0], ctl_start=ctl_on[cut[0]], cut_by=cut[1])
        served.append(b)

    for _, rebuild_start, back_to_normal in eps:
        if rebuild_start is None or back_to_normal is not None:
            continue
        for i, b in enumerate(served):
            if b.peak > rebuild_start:
                if not b.rebuild_end_not_recorded:
                    served[i] = replace(b, rebuild_end_not_recorded=True)
                break

    return tuple(served)


def _build_up(
    series: list[tuple[date, float]], trough: int, peak: int, today: date, *, ongoing: bool
) -> FoundBuildUp:
    return FoundBuildUp(
        start=series[trough][0],
        peak=series[peak][0],
        ctl_start=series[trough][1],
        ctl_peak=series[peak][1],
        ongoing=ongoing,
        through=today if ongoing else None,
        ctl_today=series[-1][1] if ongoing else None,
    )
