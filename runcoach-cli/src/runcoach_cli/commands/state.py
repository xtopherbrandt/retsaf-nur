"""``runcoach state`` -- threshold pace, the endurance exponent, critical speed, running economy and
durability from ``GET /state``, with the races, workouts and stretches used and excluded.

The first line is the estimate, in this shape (illustrative figures, not an athlete's):
``Threshold pace 4:30/km (80 %: 4:21-4:39), error 2.6 %, medium (the error alone reads high; only a
race raises it), from 3 races, the last on <date>``, the interval fast end first; the error is left
out when the API serves none (or a null or non-finite one); the bracket follows the label only when
the API serves ``confidence_capped`` true (F043 reference section 3). Since F043 only races set the
value (reference section 2): the b line follows, ``Races converted to 60 minutes with b 1.0391
(fitted, high)`` (the label is the served ``riegel_exponent`` entry's) or ``... b 1.06 (population:
b could not be fitted from the races)``, then one line per race used (date, timer time, GAP pace as
run and at 60 minutes to a tenth of a second, the gain it entered with, its degraded-GPS percentage
and its weight), then one per race or workout excluded
(date, a workout's admission, and the reason in words), then the workouts of the last 42 days
(reference section 4) under a header, one line each, newest first:
``  2026-11-20 Goal Pace Run  20:00 at 4:26.8/km  target 4:24-4:36  3.0 % slower than threshold``,
then ``  confirmed`` on one that confirmed; several targets joined with ``, ``, ``no speed target``
when none, the percentage left out when ``vs_threshold`` is null. When every race used lasted
under 30 minutes the API sets ``short_races_only`` and a warning line follows the estimate.

Every F043 field is read with ``.get``: a body from an API before it (workouts among the efforts,
no ``held_pace_s_per_km``, no b fields) prints as it did, a workout used on its own line (the same
fields, with what admitted it after the date and its counted time and blocks in place of the
duration) and each GAP pace in whole seconds.

A workout's admission is the served ``admitted_by`` in words: ``(tag)`` for one tagged Training in
Connect, ``(name Progression Run)`` for one whose workout name is listed in the API's
``threshold_workout_names``, ``(tag, name Goal Pace Run)`` for both, the name printed only beside
the ``name`` admitter. The workout minimums print as ``m:ss`` from the served parameters: a work rep
counts from ``workout_min_rep_s`` (4:50) and the counted reps must sum to ``workout_min_active_s``
(9:50).

An effort's weight is its share of today's estimate, computed here from the served gains: the
estimate is ``sum_i w_i * x_i`` with ``w_i = K_i * prod_{j>i}(1 - K_j)``, which sums to 1 because
the first gain is 1. Each effort's ``kind`` is read as ``race`` when absent, so an API from before
threshold workouts still renders; an absent, null or empty ``admitted_by`` prints no parenthesis,
so an API from before the admission fields renders too.

With no qualifying race the first line says a race, not a workout, gives a threshold and how to tag
one; ``<its date>`` in it is printed as is, for the athlete to fill in. When the API serves ``estimate_not_finite`` (an effort's
GAP pace so far out of range that the estimate overflows), the first line says so and the efforts
used are still listed, so the athlete can find the one. Both exit 0.

After the threshold lines comes the endurance exponent block, from the ``riegel_exponent`` entry
(F029 reference section 6). A fitted b prints to three decimals with its 80 % interval, its label,
the race count, the window and the shortest and longest GAP-equivalent distance used: ``Endurance
exponent b 1.060 (80 %: 1.035 to 1.084), high, from 8 races in the last 1095 days, 5.0 to 42.5 km``;
when a race is fading the count by weight follows the window, cut to one decimal (``from 4 races in
the last 1095 days, 3.7 counting the fade, 5.0 to 42.2 km``), and with every weight 1 nothing does.
Below the bar the population value prints with why (too few races; too few counted by their weight,
``3 races in the last 1095 days, 2.7 counting the fade; 3 are needed``, when a fading race is what
leaves the count short; or the races too close in distance, the longest under twice the shortest,
whether at one distance or at several), the number the fitness screen excluded when any were, and a
line on how to tag a race; a fitted b under 1 adds a warning line. Then one ``Race
in b`` line per race used (distance, GAP-equivalent distance, time, the day-before fitness and its
change over the four weeks in words, ``fell 3 %``, ``rose 5 %`` or ``no change``, the weight, and
the residual against the line when one is served) and one ``Race left out of b`` line per race
excluded with its reason in words. The labels differ
from the threshold block's ``Race used`` and ``Race excluded``, so a race in both blocks is not
printed twice under one label with different figures.
An entry with ``estimate_not_finite`` says so and still lists the races. A body with no
``riegel_exponent`` entry (an API from before it) prints a line saying so in its place, and exits 0.

Then comes the critical speed block, from the ``critical_speed`` entry (F033 reference section 6):
``Critical speed 4:29/km (80 %: 4:21 to 4:38), low``, the interval fast end first and the label
counting the short races among the stretches kept (F034 reference section 1: two or more read
``high`` only when one of them is kept at a stretch of 5 minutes or less, else ``medium``). A
``low`` fit's direction line, or the held line when the API serves ``label_held_at_medium`` true
(F034 reference section 4), follows the CS line; an API from before that key prints no held line.
Then ``D' 134 m (80 %: 59 to 209 m)``, with a note when D' is at or below 0. Unavailable, one line
gives the reason in words (the far-off excess in s/km for ``longest_far_off``, over the served cut
of 4 s/km) and no D' line follows. Then one ``Stretch`` line per best stretch
served, kept or dropped (length and pace as ``m:ss``, the run's date and name, ``unnamed`` when it
has none, and ``kept`` or why it was dropped), one ``Left out of critical speed`` line per session
excluded with its reason in words (and whether the stored quality flags or the pace features
flagged it), and the sessions that are not runs counted on one line. A body with no
``critical_speed`` entry (an API from before it) prints a line saying so in its place, and exits 0.
D' and the far-off excess are signed figures, rounded half away from zero.

Then comes one Economy line, from the ``running_economy`` entry (F039 reference section 5), read by
name wherever the entry sits in ``determinants``: ``Economy 1.36 EF at 4:45-5:15/km (low, 3 of 6
weeks), trend stable (+0.024, -0.013, +0.037)``, the level at two decimals and the three trend
checks (W0 first) at three (the athlete's ruling of 2026-11-21, so +0.018 prints +0.018, not
+0.02), each as Python's float formatting gives it, the checks signed, a value or check that prints
as zero printed unsigned (``0.00``, ``0.000``) and a null check ``n/a``; the band is the entry's, its edges as ``m:ss`` rounded
half up. Unavailable, the line says why: ``Economy: not enough easy-pace running lately (2 of 6
weeks)``, ``Economy: not computable (a value is not finite)`` or ``Economy: saved rows
unreadable``, and an unknown reason prints as served. A body with no ``running_economy`` entry (an
API from before it) prints ``Economy: not served by this API; update it and restart`` in its place.

Last comes one Durability line, from the ``durability`` entry (F040 reference section 5), read by
name wherever the entry sits in ``determinants``: ``Durability 0.2 % late-run fade (low, emerging, 4
long runs in 12 weeks), trend unknown (n/a, n/a, n/a)``, the level (the median late-run fade) at
one decimal and the three trend checks (W0 first) at two (the athlete's ruling of 2026-11-21, so
-0.96 prints -0.96, not -1.0), each as Python's float formatting gives it, the checks signed, a
value or check that prints as zero printed unsigned (``0.0``, ``0.00``) and a null check ``n/a``; with
``not_filled`` above zero, ``, 1 not filled`` follows the run count inside the brackets, and
``emerging`` is named only when the entry serves it true. Unavailable, the line says why:
``Durability: not enough long runs lately (2 in 12 weeks)`` (the served ``runs_counted``),
``Durability: 1 long run not filled; run runcoach response fill`` (the served ``not_filled``,
``3 long runs`` when plural), ``Durability: not computable (a value is not finite)`` or
``Durability: saved rows unreadable``, and an unknown reason prints as served. A body with no
``durability`` entry (an API from before it) ends with ``Durability: not served by this API; update
it and restart``, and exits 0.

Dates print in the response's ``timezone`` (the API's ``athlete_timezone``), not the computer's.
Paces and durations are rounded half up, as ``runcoach sessions`` rounds them. ``--as-of`` is sent
as given; the API reads and refuses it. An unreachable API, a status other than 200 and a body that
cannot be read each print an error and exit 1, as ``runcoach sessions`` does.

Served text printed as served (a workout name, an unknown reason, an unknown unavailable value, a
non-200 body cut to 200 characters, and the text of a body that cannot be read) passes through
``sessions._printable``, so a control character prints as ``?`` and cannot start a second line or
reach the terminal as an escape sequence.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
import typer

from runcoach_cli import config
from runcoach_cli.api_client import ApiUnreachableError, get_state
from runcoach_cli.commands.profile import _fail
from runcoach_cli.commands.sessions import _half_up_seconds, _printable, _write_utf8, format_duration, format_pace

DETERMINANT = "functional_threshold_pace"

# A non-200 body is printed cut to this many characters, as ``runcoach sync`` cuts one.
ERROR_TEXT_CHARS = 200

RACE = "race"
WORKOUT = "threshold_workout"
KIND_WORDS = {RACE: "Race", WORKOUT: "Workout"}

# A threshold workout's least counted time and least work-rep length when the body's ``parameters``
# carry no ``workout_min_active_s`` or ``workout_min_rep_s``. An API from before the rep rule
# served no rep minimum and summed every active lap against a 600 s minimum; one from before the
# parameters block held that same minimum. Each is the figure such an API applied, so the words
# describe the rule that excluded the workout, not today's.
DEFAULT_WORKOUT_MIN_ACTIVE_S = 600
DEFAULT_WORKOUT_MIN_REP_S = 290

# What admitted a workout, as ``GET /state`` serves ``admitted_by``, in the words printed after
# the date. ``name`` carries the served ``workout_name`` after it.
ADMITTED_BY_TAG = "tag"
ADMITTED_BY_NAME = "name"
ADMITTERS = (ADMITTED_BY_TAG, ADMITTED_BY_NAME)

# Each exclusion reason the API serves, in words. A reason not listed prints as served. ``{date}``
# is the excluded effort's date, ``{minimum}`` the served least counted time of a workout and
# ``{rep}`` the served least work-rep length, both as ``m:ss``.
#
# ``smart_recording`` names both modes: the ingest sets that one flag for a ``smart`` and an
# ``irregular`` recording-interval verdict alike (every verdict but ``1hz``), and ``GET /state``
# serves the flag, not the verdict, so nothing here can tell the two apart.
REASON_WORDS = {
    "outside_threshold_band": "not 20 minutes to 2 hours long",
    "distance_regressed": "its distance went backwards in the recording",
    "smart_recording": "recorded in smart or irregular recording mode",
    "gap_pace_unavailable": "no grade-adjusted pace",
    "summary_unreadable": "its stored summary could not be read",
    "quality_flags_unreadable": "its stored quality flags could not be read",
    "features_unavailable": "its pace features could not be computed",
    "laps_not_read": "its laps have not been read: run runcoach sync laps --since {date}",
    "lap_times_unreadable": "its stored lap times could not be read",
    "no_workout_steps": "no lap of a work step",
    "no_sustained_work": "no work rep of {rep} or longer",
    "active_time_below_minimum": "under {minimum} of counted work reps",
    "laps_unreadable": "its stored laps could not be read",
}

UNAVAILABLE_LINES = {
    "no_qualifying_effort": (
        "Threshold pace unavailable: no tagged race of 20 minutes to 2 hours. A race, not a workout, gives a "
        "threshold: mark a race or time trial as Race in Garmin Connect, then run runcoach sync tags --since "
        "<its date>. Threshold workouts (tagged Training, or with a workout name listed in the API's "
        "threshold_workout_names) confirm it once a race has set it, and are listed."
    ),
    "estimate_not_finite": (
        "Threshold pace unavailable: a race's grade-adjusted pace is out of range, so the "
        "estimate could not be computed. Check the races used below."
    ),
}

SHORT_RACES_LINE = (
    "All races used are under 30 minutes: threshold is converted from short races only; a longer race (10K to "
    "half marathon) or time trial would check it."
)

# The b line (F043 reference section 2 item 3): the exponent every race of this read was converted
# with, and why the population value was used when it was. A reason not listed prints as served.
B_LINE = "Races converted to 60 minutes with b {b} ({source})"
B_FALLBACK_WORDS = {
    "b_unavailable": "the endurance exponent could not be read",
    "population_default": "b could not be fitted from the races",
    "below_one": "the fitted b reads below 1",
    "low_confidence": "the fitted b is labelled low",
}

# The heading's words when the label cap lowered the served label (F043 reference section 3).
CAPPED_WORDS = "{label} (the error alone reads {from_error}; only a race raises it)"

# The workout check list (F043 reference section 4): a header, then one line per workout, newest
# first. ``{days}`` is the served ``workout_check_days`` and ``{tolerance}`` the served
# ``confirm_tolerance`` as a percentage printed with ``:g``, so the shipped 0.03 prints "3".
WORKOUT_CHECK_HEADER = (
    "Threshold workouts of the last {days} days (one within {tolerance} % of the threshold before it confirms "
    "it, so the next race moves it less; only races set it; each % is against the threshold above):"
)
DEFAULT_WORKOUT_CHECK_DAYS = 42
DEFAULT_CONFIRM_TOLERANCE = 0.03

RIEGEL_DETERMINANT = "riegel_exponent"

# The API counts the races of b by their weight, (sum w)^2 / sum(w^2), and reads that count with
# this slack (an ulp-short count of equal weights is whole); the population line recomputes it from
# the served weights to say when the fade is what leaves the count short.
COUNT_SLACK = 1e-9


def _effective_count(weights: list[float]) -> float:
    squares = sum(w * w for w in weights)
    return sum(weights) ** 2 / squares if squares > 0 else 0.0


# Each reason a race is left out of b, in words (F029 reference section 2). ``fitness_dropped``
# and ``outside_window`` carry figures and are worded where the line is built; a reason not listed
# prints as served.
RIEGEL_REASON_WORDS = {
    "admitted_as_workout": "its workout name is listed in threshold_workout_names, so it is read as a workout",
    "summary_unreadable": REASON_WORDS["summary_unreadable"],
    "duration_unavailable": "no timer or summary duration",
    "quality_flags_unreadable": REASON_WORDS["quality_flags_unreadable"],
    "distance_regressed": REASON_WORDS["distance_regressed"],
    "smart_recording": REASON_WORDS["smart_recording"],
    "features_unavailable": REASON_WORDS["features_unavailable"],
    "grade_clamped": "a grade was outside the adjustment's range",
    "gap_pace_unavailable": REASON_WORDS["gap_pace_unavailable"],
}

RIEGEL_TAGGING_LINE = "Mark a race as Race in Garmin Connect and run runcoach sync tags --since <its date>"
RIEGEL_BELOW_ONE_LINE = (
    "b reads below 1: a race used was probably not all-out, or a trail race; check the races listed"
)
RIEGEL_NOT_FINITE_LINE = "Endurance exponent unavailable: a race's figures are out of range; check the races listed"
RIEGEL_NOT_SERVED_LINE = "Endurance exponent: not served by this API; update it and restart"

CS_DETERMINANT = "critical_speed"

# Each reason a session is left out of critical speed, in words (F033 reference section 2), and the
# drop reason of a stretch. ``not_running`` prints as one count line, not per session. A flag
# reason (``distance_regressed``, ``smart_recording``) can come from the stored quality flags or
# from the pace features (F013): the served ``source`` is worded after the reason by
# ``CS_SOURCE_WORDS``. ``{length}`` is the beating length as ``m:ss``. A reason not listed prints
# as served.
CS_NOT_RUNNING = "not_running"
CS_BEATEN = "beaten_by_longer"
CS_REASON_WORDS = {
    "declared_capture": "a declared resting capture, not a run",
    "quality_flags_unreadable": REASON_WORDS["quality_flags_unreadable"],
    "distance_regressed": REASON_WORDS["distance_regressed"],
    "smart_recording": REASON_WORDS["smart_recording"],
    "features_unavailable": REASON_WORDS["features_unavailable"],
    "grade_clamped": RIEGEL_REASON_WORDS["grade_clamped"],
    CS_BEATEN: "a longer stretch was faster ({length})",
}
CS_SOURCE_WORDS = {"stored": "by its stored quality flags", "f013": "by its pace features"}

# Each unavailable reason in words, after ``Critical speed unavailable: ``. ``{window}``,
# ``{as_of}``, ``{min_stretches}``, ``{kept}``, ``{shortest}``, ``{longest}``, ``{excess}`` and
# ``{far}`` are filled from the entry and its parameters.
CS_UNAVAILABLE_WORDS = {
    "no_candidate_runs": "no run in the {window} days to {as_of} could be read",
    "too_few_stretches": "{kept} kept; {min_stretches} are needed",
    "spread_too_narrow": (
        "the stretches kept do not span far enough: the shortest must be {shortest} or less and the "
        "longest {longest} or more"
    ),
    "longest_far_off": (
        "the longest stretch kept is {excess} s/km slower than the next-longest predicts, more than {far}; "
        "the longest run below its best, or the next-longest read fast (for example a GPS over-read or an "
        "unmarked descent), can cause it"
    ),
    "estimate_not_finite": "the fit's figures are out of range; check the stretches listed",
}
CS_NOT_SERVED_LINE = "Critical speed: not served by this API; update it and restart"

# The direction lines after the CS line. A ``low`` fit has no short race among its stretches, and a
# training stretch is rarely all-out. CS normally reads a little faster than threshold pace; the
# note prints when CS reads slower by 1 s/km or more, rounded half away from zero.
CS_LOW_LINE = (
    "No short race among the stretches kept: critical speed likely reads slow, as training stretches are "
    "rarely all-out; one short race (30 minutes or less, tagged Race, with its stretch kept) would raise "
    "the label."
)
# Printed in the low line's place when the API serves ``label_held_at_medium`` true (F034 reference
# section 4): two or more short races are kept, none at a stretch of ``max_shortest_s`` or less.
CS_HELD_LINE = (
    "Two or more short races are kept, but none fills a 2-5 minute stretch: held at medium, as a training "
    "short end can read critical speed 1-2 s/km fast; a short race kept at a 2-5 minute stretch (a mile, "
    "1500 m or 3K race is the likeliest) would lift it."
)
CS_HELD_KEY = "label_held_at_medium"
CS_SLOWER_THAN_THRESHOLD_LINE = (
    "Critical speed normally reads a little faster than threshold pace; here it reads {n} s/km slower."
)

ECONOMY_DETERMINANT = "running_economy"

# The level is read over the last 6 local weeks, W-5 .. W0 (F039 reference section 2).
ECONOMY_WEEKS = 6
ECONOMY_LABELS = ("low", "medium")
ECONOMY_TRENDS = ("improving", "stable", "declining", "unknown")
ECONOMY_CHECKS = 3

# Each unavailable reason's line (F039 reference section 5). ``{valued}`` is the served
# ``weeks_valued``. A reason not listed prints as served after ``Economy unavailable: ``.
ECONOMY_UNAVAILABLE_LINES = {
    "too_few_weeks": "Economy: not enough easy-pace running lately ({valued} of " + str(ECONOMY_WEEKS) + " weeks)",
    "estimate_not_finite": "Economy: not computable (a value is not finite)",
    "rows_unreadable": "Economy: saved rows unreadable",
}
ECONOMY_NOT_SERVED_LINE = "Economy: not served by this API; update it and restart"

DURABILITY_DETERMINANT = "durability"

# The level is read over the last 12 local weeks, W-11 .. W0 (F040 reference section 3).
DURABILITY_WEEKS = 12
DURABILITY_LABELS = ("low",)
DURABILITY_TRENDS = ("improving", "stable", "declining", "unknown")
DURABILITY_CHECKS = 3

# Each unavailable reason's line (F040 reference section 5). ``{counted}`` is the served
# ``runs_counted`` and ``{runs}`` the served ``not_filled`` with its noun. A reason not listed
# prints as served after ``Durability unavailable: ``.
DURABILITY_UNAVAILABLE_LINES = {
    "too_few_runs": "Durability: not enough long runs lately ({counted} in " + str(DURABILITY_WEEKS) + " weeks)",
    "run_fill": "Durability: {runs} not filled; run runcoach response fill",
    "estimate_not_finite": "Durability: not computable (a value is not finite)",
    "rows_unreadable": "Durability: saved rows unreadable",
}
DURABILITY_NOT_SERVED_LINE = "Durability: not served by this API; update it and restart"


def _number(value: Any, what: str) -> float:
    """``value`` as a finite float; a bool, a string, a null or a non-finite number is malformed."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{what} is not a number")
    return float(value)


def _mss(seconds: float) -> str:
    """``m:ss`` from seconds rounded half up, without a unit: a pace in seconds per km or a length
    of time."""
    minutes, secs = divmod(_half_up_seconds(seconds), 60)
    return f"{minutes}:{secs:02d}"


def _date(start_time: Any, zone: ZoneInfo) -> str:
    """The ``YYYY-MM-DD`` of a served instant in ``zone``."""
    when = datetime.fromisoformat(start_time)
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(zone).strftime("%Y-%m-%d")


def _gain(value: Any) -> str:
    return f"{_number(value, 'gain'):.2f}"


def _degraded(value: Any) -> str:
    if value is None:
        return "-"
    return f"{_number(value, 'gps_degraded_fraction') * 100:.1f} %"


def _gap_pace(value: Any) -> str:
    """A race's GAP pace; one too large to print as minutes is printed in seconds per km."""
    pace = _number(value, "gap_pace_s_per_km")
    if pace >= 1e9:
        return f"{pace:g} s/km"
    return format_pace(pace)


def _tenths_pace(value: Any, what: str) -> str:
    """A pace as ``m:ss.s/km``, rounded half up to a tenth of a second; one too large to print as
    minutes is printed in seconds per km."""
    pace = _number(value, what)
    if pace >= 1e9:
        return f"{pace:g} s/km"
    minutes, tenths = divmod(math.floor(pace * 10 + 0.5), 600)
    return f"{minutes}:{tenths // 10:02d}.{tenths % 10}/km"


def _kind(row: dict) -> str:
    """A served effort's or exclusion's ``kind``; ``race`` when absent (an API from before workouts)."""
    kind = row.get("kind", RACE)
    if kind not in KIND_WORDS:
        raise ValueError(f"kind {kind!r} is not race or threshold_workout")
    return kind


def _admission(row: dict) -> str:
    """A workout's admission after the date, ``" (tag, name Goal Pace Run)"`` from the served
    ``admitted_by`` and ``workout_name``; empty when ``admitted_by`` is absent, null or empty (an
    API from before the admission fields, or a race). The name is printed beside the ``name``
    admitter only, and only when it is a non-empty string."""
    admitted_by = row.get("admitted_by")
    if admitted_by is None or admitted_by == []:
        return ""
    if not isinstance(admitted_by, list) or any(a not in ADMITTERS for a in admitted_by):
        raise ValueError(f"admitted_by {admitted_by!r} is not a list of tag and name")
    name = row.get("workout_name")
    words = [
        f"{ADMITTED_BY_NAME} {_printable(name)}" if a == ADMITTED_BY_NAME and isinstance(name, str) and name else a
        for a in admitted_by
    ]
    return f" ({', '.join(words)})"


def weights(gains: list[float]) -> list[float]:
    """Each effort's share of the estimate, from the gains in start-time order:
    ``w_i = K_i * prod_{j>i}(1 - K_j)``. They sum to 1 when the first gain is 1."""
    out: list[float] = []
    later = 1.0
    for gain in reversed(gains):
        out.append(gain * later)
        later *= 1.0 - gain
    return out[::-1]


def _percent(weight: float) -> str:
    return f"{_half_up_seconds(weight * 100)} %"


def _count(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


LABELS = ("low", "medium", "high")


def _error_clause(det: dict) -> str:
    """The served ``error`` as ``, error 2.6 %``: a percent to one decimal, rounded half up. Empty
    when the body has no ``error`` (an older API) or it is null or not finite."""
    error = det.get("error")
    if error is None or (isinstance(error, float) and not math.isfinite(error)):
        return ""
    tenths = math.floor(_number(error, "error") * 1000 + 0.5)
    return f", error {tenths / 10:.1f} %"


def _estimate_line(det: dict, estimate: dict, efforts: list[dict], zone: ZoneInfo) -> str:
    """The heading: value, interval, the served error (read with ``.get``), the served label (with
    the label the error alone gives when the cap lowered it; read with ``.get``, so an API from
    before the cap prints the label alone) and the races counted."""
    value = _number(estimate["value"], "value")
    low = _number(estimate["interval"]["low"], "interval.low")
    high = _number(estimate["interval"]["high"], "interval.high")
    label = estimate["confidence"]
    if label not in LABELS:
        raise ValueError("confidence is not low, medium or high")
    capped = det.get("confidence_capped", False)
    if not isinstance(capped, bool):
        raise ValueError("confidence_capped is not true or false")
    if capped:
        from_error = det.get("confidence_from_error")
        if from_error not in LABELS:
            raise ValueError("confidence_from_error is not low, medium or high")
        label = CAPPED_WORDS.format(label=label, from_error=from_error)
    if not efforts:
        raise ValueError("an estimate with no races or workouts used")
    kinds = [_kind(effort) for effort in efforts]
    parts = [
        _count(n, word)
        for n, word in ((kinds.count(RACE), "race"), (kinds.count(WORKOUT), "workout"))
        if n
    ]
    last = max(efforts, key=lambda e: datetime.fromisoformat(e["start_time"]))
    return (
        f"Threshold pace {format_pace(value)} (80 %: {_mss(low)}-{_mss(high)}){_error_clause(det)}, {label}, "
        f"from {' and '.join(parts)}, the last on {_date(last['start_time'], zone)}"
    )


def _effort_line(effort: dict, weight: float, zone: ZoneInfo) -> str:
    """A race used (or, from an API before F043, a workout used). A race served with its
    ``held_pace_s_per_km`` prints its GAP pace as run and at 60 minutes, each to a tenth of a
    second; one without (an older API) prints its GAP pace in whole seconds, as before."""
    duration = _number(effort["duration_s"], "duration_s")
    held = effort.get("held_pace_s_per_km")
    if held is None:
        pace = _gap_pace(effort["gap_pace_s_per_km"])
    else:
        pace = (
            f"{_tenths_pace(effort['gap_pace_s_per_km'], 'gap_pace_s_per_km')} -> "
            f"{_tenths_pace(held, 'held_pace_s_per_km')} at 60 min"
        )
    tail = (
        f"GAP {pace}, gain {_gain(effort['gain'])}, "
        f"degraded GPS {_degraded(effort['gps_degraded_fraction'])}, weight {_percent(weight)}"
    )
    day = _date(effort["start_time"], zone)
    if _kind(effort) == RACE:
        return f"Race used {day}: {format_duration(duration)}, {tail}"
    blocks = effort["active_blocks"]
    if isinstance(blocks, bool) or not isinstance(blocks, int):
        raise ValueError("active_blocks is not a whole number")
    return (
        f"Workout used {day}{_admission(effort)}: {format_duration(duration)} active in "
        f"{_count(blocks, 'block')}, {tail}"
    )


def _excluded_line(row: dict, minimums: dict[str, str], zone: ZoneInfo) -> str:
    reason = row["reason"]
    if not isinstance(reason, str):
        raise ValueError("reason is not a string")
    day = _date(row["start_time"], zone)
    kind = _kind(row)
    words = REASON_WORDS[reason].format(date=day, **minimums) if reason in REASON_WORDS else _printable(reason)
    admission = _admission(row) if kind == WORKOUT else ""
    return f"{KIND_WORDS[kind]} excluded {day}{admission}: {words}"


def _workout_minimums(parameters: Any) -> dict[str, str]:
    """The served ``workout_min_active_s`` (``minimum``) and ``workout_min_rep_s`` (``rep``) as
    ``m:ss``, each defaulted when an older API does not serve it."""
    served = parameters if isinstance(parameters, dict) else {}
    out = {}
    for word, key, default in (
        ("minimum", "workout_min_active_s", DEFAULT_WORKOUT_MIN_ACTIVE_S),
        ("rep", "workout_min_rep_s", DEFAULT_WORKOUT_MIN_REP_S),
    ):
        seconds = _number(served[key], key) if key in served else default
        out[word] = _mss(seconds)
    return out


def _flag(det: dict, key: str) -> bool:
    value = det[key]
    if not isinstance(value, bool):
        raise ValueError(f"{key} is not true or false")
    return value


def _b(value: Any, what: str, places: int = 3) -> str:
    return f"{_number(value, what):.{places}f}"


def _km(value: Any, what: str) -> str:
    """Metres as ``N.N km``; ``-`` for a null."""
    if value is None:
        return "-"
    return f"{_number(value, what) / 1000:.1f} km"


def _whole(value: Any, what: str) -> str:
    """A figure rounded half up to a whole number, a negative one included."""
    return str(math.floor(_number(value, what) + 0.5))


def _fitness_change(drop: Any, bar: float) -> str:
    """A served ``fitness_drop`` (a fall positive) in words: ``fell 42 % over 4 weeks``, ``rose 5 %
    over 4 weeks``, or ``no change over 4 weeks`` when the percentage rounds to 0. The signed
    percentage is rounded half away from zero to a whole number before its sign picks the word, so
    a fall and a rise of the same size read alike. A fall that
    rounds to the screen's ``bar`` (the served ``fitness_drop``, 0.30) without equalling it is
    compared with the bar unrounded first, so a race used reads ``fell just under 30 %`` and a race
    the screen left out ``fell more than 30 %``: the same words never stand on both sides of it."""
    fall = _number(drop, "fitness_drop")
    percent = int(math.copysign(math.floor(abs(fall) * 100 + 0.5), fall))
    if percent == 0:
        return "no change over 4 weeks"
    side = ""
    if percent > 0 and percent == math.floor(bar * 100 + 0.5) and fall != bar:
        side = "more than " if fall > bar else "just under "
    return f"{'fell' if percent > 0 else 'rose'} {side}{abs(percent)} % over 4 weeks"


def _fitness(effort: dict, bar: float) -> str:
    """``fitness 36, fell 3 % over 4 weeks``: the day-before CTL and its change over the four weeks
    in words; ``(-)`` without the change, ``fitness -`` without the day-before figure."""
    if effort["fitness_before"] is None:
        return "fitness -"
    before = _whole(effort["fitness_before"], "fitness_before")
    drop = effort["fitness_drop"]
    if drop is None:
        return f"fitness {before} (-)"
    return f"fitness {before}, {_fitness_change(drop, bar)}"


def _residual(value: Any) -> str:
    """A residual as a signed percentage to one decimal, rounded half away from zero; one that rounds
    to zero prints ``0.0 %``, never ``-0.0 %``."""
    residual = _number(value, "residual")
    tenths = math.copysign(math.floor(abs(residual) * 1000 + 0.5), residual)
    return "0.0 %" if tenths == 0 else f"{tenths / 10:+.1f} %"


def _weight(value: Any) -> str:
    """A race's weight to two decimals, unless it is under 1 and would print as 1.00: then with the
    fewest decimals, up to 6, that show it under 1, and 0.999999 when even 6 round it to 1, so a
    fading race never reads as weight 1.00."""
    weight = _number(value, "weight")
    printed = f"{weight:.2f}"
    if weight >= 1 or printed != "1.00":
        return printed
    for places in range(3, 7):
        printed = f"{weight:.{places}f}"
        if not printed.startswith("1."):
            return printed
    return "0.999999"


def _riegel_effort_line(effort: dict, zone: ZoneInfo, bar: float) -> str:
    weight = _weight(effort["weight"])
    line = (
        f"Race in b {_date(effort['start_time'], zone)}: {_km(effort['distance_m'], 'distance_m')} "
        f"({_km(effort['gap_equivalent_m'], 'gap_equivalent_m')} adjusted), "
        f"{format_duration(_number(effort['duration_s'], 'duration_s'))}, {_fitness(effort, bar)}, weight {weight}"
    )
    if effort["residual"] is not None:
        line += f", {_residual(effort['residual'])} against the line"
    return line


def _riegel_excluded_line(row: dict, window: str, as_of: str, zone: ZoneInfo, bar: float) -> str:
    reason = row["reason"]
    if not isinstance(reason, str):
        raise ValueError("reason is not a string")
    day = _date(row["start_time"], zone)
    if reason == "fitness_dropped":
        earlier = _whole(row["fitness_earlier"], "fitness_earlier")
        before = _whole(row["fitness_before"], "fitness_before")
        words = f"fitness {_fitness_change(row['fitness_drop'], bar)} ({earlier} to {before})"
    elif reason == "outside_window":
        words = f"{window} days or more before {as_of}"
    elif reason in RIEGEL_REASON_WORDS:
        words = RIEGEL_REASON_WORDS[reason]
    else:
        words = _printable(reason)
    return f"Race left out of b {day}: {words}"


def _riegel_lines(det: dict, as_of: Any, zone: ZoneInfo) -> list[str]:
    """The endurance exponent block for a ``riegel_exponent`` entry (F029 reference section 6)."""
    efforts = det["efforts"]
    excluded = det["excluded"]
    if not isinstance(efforts, list) or not isinstance(excluded, list):
        raise ValueError("efforts or excluded is not a list")
    if not all(isinstance(row, dict) for row in [*efforts, *excluded]):
        raise ValueError("an entry of efforts or excluded is not an object")
    parameters = det["parameters"]
    if not isinstance(parameters, dict):
        raise ValueError("parameters is not an object")
    window = f"{_number(parameters['window_days'], 'window_days'):g}"
    bar = _number(parameters["fitness_drop"], "fitness_drop")
    population_default = _flag(det, "population_default")
    below_one = _flag(det, "below_one")

    estimate = det["estimate"]
    if estimate is not None:
        label = estimate["confidence"]
        if label not in ("low", "medium", "high"):
            raise ValueError("confidence is not low, medium or high")
        low = _b(estimate["interval"]["low"], "interval.low")
        high = _b(estimate["interval"]["high"], "interval.high")
        races = _count(len(efforts), "race")
        if population_default:
            min_races = _number(parameters["min_races"], "min_races")
            min_spread = _number(parameters["min_spread"], "min_spread")
            counted = _effective_count([_number(e["weight"], "weight") for e in efforts])
            # The spread is judged over the adjusted distances served; it needs two of them.
            known = [_number(e["gap_equivalent_m"], "gap_equivalent_m") for e in efforts if e["gap_equivalent_m"] is not None]
            spread_short = len(known) >= 2 and max(known) / min(known) < min_spread
            close = ", too close in distance" if spread_short else ""
            twice = " and the longest must be at least twice the shortest" if spread_short else ""
            if len(efforts) < min_races:
                why = f"{races} in the last {window} days{close}; {min_races:g} are needed{twice}"
            elif counted + COUNT_SLACK < min_races:
                # Cut, not rounded, to one decimal: a count short of the bar never prints as 3.0.
                tenths = math.floor(counted * 10) / 10
                why = (
                    f"{races} in the last {window} days, {tenths:.1f} counting the fade{close}; "
                    f"{min_races:g} are needed{twice}"
                )
            else:
                why = (
                    f"{races} in the last {window} days, too close in distance; "
                    "the longest must be at least twice the shortest"
                )
            screened = sum(1 for row in excluded if row["reason"] == "fitness_dropped")
            if screened:
                why += f", {screened} excluded by the fitness screen"
            lines = [
                f"Endurance exponent b {_b(estimate['value'], 'value', 2)} (population default, 80 %: {low} to "
                f"{high}), {label}: {why}",
                RIEGEL_TAGGING_LINE,
            ]
        else:
            if not efforts:
                raise ValueError("an estimate of b with no races used")
            distances = [_number(e["gap_equivalent_m"], "gap_equivalent_m") / 1000 for e in efforts]
            counted = _effective_count([_number(e["weight"], "weight") for e in efforts])
            fade = ""
            if counted + COUNT_SLACK < len(efforts):
                # Cut, not rounded, as on the population line: a fading race never reads as counted whole.
                fade = f", {math.floor(counted * 10) / 10:.1f} counting the fade"
            lines = [
                f"Endurance exponent b {_b(estimate['value'], 'value')} (80 %: {low} to {high}), {label}, from "
                f"{races} in the last {window} days{fade}, {min(distances):.1f} to {max(distances):.1f} km"
            ]
        if below_one:
            lines.append(RIEGEL_BELOW_ONE_LINE)
    else:
        reason = det["unavailable"]
        if not isinstance(reason, str):
            raise ValueError("no estimate of b and no unavailable reason")
        if reason == "estimate_not_finite":
            lines = [RIEGEL_NOT_FINITE_LINE]
        else:
            lines = [f"Endurance exponent unavailable: {_printable(reason)}."]
    lines += [_riegel_effort_line(effort, zone, bar) for effort in efforts]
    if excluded:
        as_of_day = _date(as_of, zone)
        lines += [_riegel_excluded_line(row, window, as_of_day, zone, bar) for row in excluded]
    return lines


def _away(value: float, places: int) -> float:
    """``value`` rounded half away from zero to ``places`` decimals; a figure that rounds to zero is
    ``0.0``, never ``-0.0``."""
    scale = 10**places
    rounded = math.copysign(math.floor(abs(value) * scale + 0.5), value) / scale
    return rounded + 0.0


def _metres(value: Any, what: str) -> str:
    """Metres to a whole number, rounded half away from zero (D' can be negative)."""
    return f"{_away(_number(value, what), 0):.0f}"


def _excess(value: Any, far: float) -> str:
    """The far-off excess in s/km to one decimal, rounded half away from zero. One over the bar that
    rounds to it or under reads ``just over`` the bar, so the line never says the served bar itself
    (4.0 when the API serves a cut of 4) is too far."""
    excess = _number(value, "far_off_excess_s_per_km")
    tenths = _away(excess, 1)
    if excess > far and tenths <= far:
        return f"just over {far:g}"
    return f"{tenths:.1f}"


def _cs_stretch_line(row: dict, zone: ZoneInfo) -> str:
    length = _number(row["length_s"], "length_s")
    pace = row["pace_s_per_km"]
    pace_words = "-" if pace is None else format_pace(_number(pace, "pace_s_per_km"))
    name = row["name"]
    run = _printable(name) if isinstance(name, str) and name else "unnamed"
    drop = row["drop_reason"]
    if drop is None:
        kept = "kept"
    elif drop == CS_BEATEN:
        kept = "dropped, " + CS_REASON_WORDS[CS_BEATEN].format(length=_mss(_number(row["beaten_by_s"], "beaten_by_s")))
    elif isinstance(drop, str):
        kept = f"dropped, {_printable(drop)}"
    else:
        raise ValueError("drop_reason is not a string")
    return f"Stretch {_mss(length)} at {pace_words}, {_date(row['start_time'], zone)} {run}: {kept}"


def _cs_excluded_line(row: dict, zone: ZoneInfo) -> str:
    reason = row["reason"]
    if not isinstance(reason, str):
        raise ValueError("reason is not a string")
    words = CS_REASON_WORDS[reason] if reason in CS_REASON_WORDS else _printable(reason)
    source = row.get("source")
    if source is not None:
        words += f", {CS_SOURCE_WORDS[source]}" if source in CS_SOURCE_WORDS else f", {_printable(str(source))}"
    return f"Left out of critical speed {_date(row['start_time'], zone)}: {words}"


def _held(det: dict, label: str) -> bool:
    """Whether a fitted entry is held at ``medium``. An API from before the hold serves no key and
    holds nothing; a served value that is not true or false, or true on a ``low`` or ``high`` fit,
    is malformed."""
    if CS_HELD_KEY not in det:
        return False
    held = _flag(det, CS_HELD_KEY)
    if held and label != "medium":
        raise ValueError(f"{CS_HELD_KEY} is true on a {label} fit")
    return held


def _cs_lines(det: dict, as_of: Any, zone: ZoneInfo, threshold: float | None = None) -> list[str]:
    """The critical speed block for a ``critical_speed`` entry (F033 reference section 6).
    ``threshold`` is the served threshold pace in s/km, ``None`` when it is unavailable."""
    stretches = det["stretches"]
    excluded = det["excluded"]
    if not isinstance(stretches, list) or not isinstance(excluded, list):
        raise ValueError("stretches or excluded is not a list")
    if not all(isinstance(row, dict) for row in [*stretches, *excluded]):
        raise ValueError("an entry of stretches or excluded is not an object")
    parameters = det["parameters"]
    if not isinstance(parameters, dict):
        raise ValueError("parameters is not an object")

    estimate = det["estimate"]
    if estimate is not None:
        label = estimate["confidence"]
        if label not in ("low", "medium", "high"):
            raise ValueError("confidence is not low, medium or high")
        low = _mss(_number(estimate["interval"]["low"], "interval.low"))
        high = _mss(_number(estimate["interval"]["high"], "interval.high"))
        value = _number(estimate["value"], "value")
        lines = [f"Critical speed {format_pace(value)} (80 %: {low} to {high}), {label}"]
        if label == "low":
            lines.append(CS_LOW_LINE)
        if _held(det, label):
            lines.append(CS_HELD_LINE)
        if threshold is not None:
            slower = _away(value - threshold, 0)
            if slower >= 1:
                lines.append(CS_SLOWER_THAN_THRESHOLD_LINE.format(n=f"{slower:.0f}"))
        d_prime = det["d_prime"]
        if not isinstance(d_prime, dict):
            raise ValueError("d_prime is not an object")
        line = (
            f"D' {_metres(d_prime['value_m'], 'd_prime.value_m')} m (80 %: {_metres(d_prime['low_m'], 'd_prime.low_m')} "
            f"to {_metres(d_prime['high_m'], 'd_prime.high_m')} m)"
        )
        if _flag(det, "d_prime_not_positive"):
            line += ", at or below 0: every kept stretch ran at the same average speed to rounding"
        lines.append(line)
    else:
        reason = det["unavailable"]
        if not isinstance(reason, str):
            raise ValueError("no estimate of critical speed and no unavailable reason")
        if reason in CS_UNAVAILABLE_WORDS:
            kept = sum(1 for row in stretches if row["drop_reason"] is None)
            far = _number(parameters["far_off_s_per_km"], "far_off_s_per_km")
            excess = det["far_off_excess_s_per_km"]
            words = CS_UNAVAILABLE_WORDS[reason].format(
                window=f"{_number(parameters['window_days'], 'window_days'):g}",
                as_of=_date(as_of, zone),
                kept="1 stretch" if kept == 1 else f"{kept} stretches",
                min_stretches=f"{_number(parameters['min_stretches'], 'min_stretches'):g}",
                shortest=_mss(_number(parameters["max_shortest_s"], "max_shortest_s")),
                longest=_mss(_number(parameters["min_longest_s"], "min_longest_s")),
                far=f"{far:g}",
                excess=_excess(excess, far) if reason == "longest_far_off" else "",
            )
            lines = [f"Critical speed unavailable: {words}"]
        else:
            lines = [f"Critical speed unavailable: {_printable(reason)}."]
    lines += [_cs_stretch_line(row, zone) for row in stretches]
    lines += [_cs_excluded_line(row, zone) for row in excluded if row["reason"] != CS_NOT_RUNNING]
    others = sum(1 for row in excluded if row["reason"] == CS_NOT_RUNNING)
    if others:
        lines.append(
            "1 other session in the window is not a run"
            if others == 1
            else f"{others} other sessions in the window are not runs"
        )
    return lines


def _places(value: float, places: int, signed: bool = False) -> str:
    """``value`` at ``places`` decimals as Python's float formatting gives it, signed when asked;
    one that prints as zero prints unsigned (``0.000``), never ``-0.000`` or ``+0.000``."""
    printed = f"{value:+.{places}f}" if signed else f"{value:.{places}f}"
    zero = f"{0:.{places}f}"
    return zero if printed in (f"-{zero}", f"+{zero}") else printed


def _two_places(value: float, signed: bool = False) -> str:
    """``value`` at 2 decimals (``_places``); one that prints as zero prints ``0.00``."""
    return _places(value, 2, signed)


def _weeks_valued(det: dict) -> int:
    valued = det["weeks_valued"]
    if isinstance(valued, bool) or not isinstance(valued, int) or not 0 <= valued <= ECONOMY_WEEKS:
        raise ValueError(f"weeks_valued is not a whole number from 0 to {ECONOMY_WEEKS}")
    return valued


def _economy_line(det: dict) -> str:
    """The Economy line for a ``running_economy`` entry (F039 reference section 5)."""
    trend = det["trend"]
    if not isinstance(trend, dict):
        raise ValueError("trend is not an object")
    estimate = det["estimate"]
    reason = det["unavailable"]
    if estimate is None:
        if not isinstance(reason, str):
            raise ValueError("no economy estimate and no unavailable reason")
        if reason == "too_few_weeks":
            return ECONOMY_UNAVAILABLE_LINES[reason].format(valued=_weeks_valued(det))
        if reason in ECONOMY_UNAVAILABLE_LINES:
            return ECONOMY_UNAVAILABLE_LINES[reason]
        return f"Economy unavailable: {_printable(reason)}."
    if reason is not None:
        raise ValueError("an economy estimate with an unavailable reason")
    if not isinstance(estimate, dict):
        raise ValueError("estimate is not an object")
    value = _number(estimate["value"], "value")
    label = estimate["confidence"]
    if label not in ECONOMY_LABELS:
        raise ValueError("confidence is not low or medium")
    band = det["band"]
    if not isinstance(band, dict):
        raise ValueError("band is not an object")
    fast = _number(band["from_s_km"], "band.from_s_km")
    slow = _number(band["to_s_km"], "band.to_s_km")
    if fast > slow:
        raise ValueError("band.from_s_km is after band.to_s_km")
    direction = trend["direction"]
    if direction not in ECONOMY_TRENDS:
        raise ValueError("direction is not improving, stable, declining or unknown")
    checks = trend["checks"]
    if not isinstance(checks, list) or len(checks) != ECONOMY_CHECKS:
        raise ValueError(f"checks is not a list of {ECONOMY_CHECKS}")
    # The checks print at 3 decimals (the athlete's ruling of 2026-11-21), one more than the level.
    words = ["n/a" if c is None else _places(_number(c, "check"), 3, signed=True) for c in checks]
    return (
        f"Economy {_two_places(value)} EF at {_mss(fast)}-{_mss(slow)}/km ({label}, {_weeks_valued(det)} of "
        f"{ECONOMY_WEEKS} weeks), trend {direction} ({', '.join(words)})"
    )


def _one_place(value: float, signed: bool = False) -> str:
    """``value`` at 1 decimal (``_places``); one that prints as zero prints ``0.0``."""
    return _places(value, 1, signed)


def _served_count(det: dict, key: str) -> int:
    """The served ``key`` as a whole number of 0 or more; a bool, a float or a string is malformed."""
    count = det[key]
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise ValueError(f"{key} is not a whole number of 0 or more")
    return count


def _durability_line(det: dict) -> str:
    """The Durability line for a ``durability`` entry (F040 reference section 5)."""
    trend = det["trend"]
    if not isinstance(trend, dict):
        raise ValueError("trend is not an object")
    emerging = det["emerging"]
    if not isinstance(emerging, bool):
        raise ValueError("emerging is not true or false")
    estimate = det["estimate"]
    reason = det["unavailable"]
    if estimate is None:
        if not isinstance(reason, str):
            raise ValueError("no durability estimate and no unavailable reason")
        if reason == "too_few_runs":
            return DURABILITY_UNAVAILABLE_LINES[reason].format(counted=_served_count(det, "runs_counted"))
        if reason == "run_fill":
            not_filled = _served_count(det, "not_filled")
            if not_filled == 0:
                raise ValueError("run_fill with no run not filled")
            return DURABILITY_UNAVAILABLE_LINES[reason].format(runs=_count(not_filled, "long run"))
        if reason in DURABILITY_UNAVAILABLE_LINES:
            return DURABILITY_UNAVAILABLE_LINES[reason]
        return f"Durability unavailable: {_printable(reason)}."
    if reason is not None:
        raise ValueError("a durability estimate with an unavailable reason")
    if not isinstance(estimate, dict):
        raise ValueError("estimate is not an object")
    value = _number(estimate["value"], "value")
    label = estimate["confidence"]
    if label not in DURABILITY_LABELS:
        raise ValueError("confidence is not low")
    direction = trend["direction"]
    if direction not in DURABILITY_TRENDS:
        raise ValueError("direction is not improving, stable, declining or unknown")
    checks = trend["checks"]
    if not isinstance(checks, list) or len(checks) != DURABILITY_CHECKS:
        raise ValueError(f"checks is not a list of {DURABILITY_CHECKS}")
    # The checks print at 2 decimals (the athlete's ruling of 2026-11-21), one more than the level.
    words = ["n/a" if c is None else _places(_number(c, "check"), 2, signed=True) for c in checks]
    brackets = [label] + (["emerging"] if emerging else []) + [
        f"{_count(_served_count(det, 'runs_counted'), 'long run')} in {DURABILITY_WEEKS} weeks"
    ]
    not_filled = _served_count(det, "not_filled")
    if not_filled:
        brackets.append(f"{not_filled} not filled")
    return (
        f"Durability {_one_place(value)} % late-run fade ({', '.join(brackets)}), trend {direction} "
        f"({', '.join(words)})"
    )


def render(body: Any) -> list[str]:
    """The lines for a ``GET /state`` body, or raise ``KeyError``/``TypeError``/``ValueError`` (or
    ``ZoneInfoNotFoundError``/``OverflowError``/``OSError``) on a body that cannot be read."""
    if not isinstance(body, dict):
        raise ValueError("the body is not an object")
    zone = ZoneInfo(body["timezone"])
    lines = _threshold_lines(body, zone)
    riegel = [d for d in body["determinants"] if isinstance(d, dict) and d.get("name") == RIEGEL_DETERMINANT]
    if riegel:
        lines += _riegel_lines(riegel[0], body["as_of"], zone)
    else:
        lines.append(RIEGEL_NOT_SERVED_LINE)
    cs = [d for d in body["determinants"] if isinstance(d, dict) and d.get("name") == CS_DETERMINANT]
    if cs:
        lines += _cs_lines(cs[0], body["as_of"], zone, _threshold_value(body))
    else:
        lines.append(CS_NOT_SERVED_LINE)
    economy = [d for d in body["determinants"] if isinstance(d, dict) and d.get("name") == ECONOMY_DETERMINANT]
    lines.append(_economy_line(economy[0]) if economy else ECONOMY_NOT_SERVED_LINE)
    durability = [
        d for d in body["determinants"] if isinstance(d, dict) and d.get("name") == DURABILITY_DETERMINANT
    ]
    lines.append(_durability_line(durability[0]) if durability else DURABILITY_NOT_SERVED_LINE)
    return lines


def _threshold_value(body: dict) -> float | None:
    """The served threshold pace in s/km, ``None`` when it is unavailable; ``_threshold_lines`` has
    already read the entry."""
    det = next(d for d in body["determinants"] if isinstance(d, dict) and d.get("name") == DETERMINANT)
    estimate = det["estimate"]
    return None if estimate is None else _number(estimate["value"], "value")


def _b_line(det: dict, body: dict) -> list[str]:
    """The b line, or none when the entry serves no ``b_used`` (an API from before F043). A fitted b
    prints to four decimals with the label of the ``riegel_exponent`` entry served beside it (none
    when that entry is absent or has no estimate); the population b prints as served with why."""
    if det.get("b_used") is None:
        return []
    b = _number(det["b_used"], "b_used")
    source = det.get("b_source")
    if source == "fitted":
        riegel = [d for d in body["determinants"] if isinstance(d, dict) and d.get("name") == RIEGEL_DETERMINANT]
        estimate = riegel[0].get("estimate") if riegel else None
        label = estimate.get("confidence") if isinstance(estimate, dict) else None
        words = f"fitted, {label}" if label in LABELS else "fitted"
        return [B_LINE.format(b=f"{b:.4f}", source=words)]
    if source == "population":
        reason = det.get("b_fallback_reason")
        if not isinstance(reason, str):
            raise ValueError("a population b with no fallback reason")
        why = B_FALLBACK_WORDS.get(reason, _printable(reason))
        return [B_LINE.format(b=f"{b:g}", source=f"population: {why}")]
    raise ValueError("b_source is not fitted or population")


def _percent_vs_threshold(value: Any) -> str:
    """``vs_threshold`` in words, one decimal rounded half away from zero: ``3.0 % slower than
    threshold``, ``1.6 % faster than threshold``, or ``0.0 % from threshold``."""
    ratio = _number(value, "vs_threshold")
    tenths = math.floor(abs(ratio) * 1000 + 0.5)
    if tenths == 0:
        return "0.0 % from threshold"
    return f"{tenths / 10:.1f} % {'slower' if ratio > 0 else 'faster'} than threshold"


def _workout_check_line(row: Any, zone: ZoneInfo) -> str:
    """One listed workout (F043 reference section 4): date, name, counted time, GAP pace to a tenth,
    the speed targets as whole-second ranges (``no speed target`` when none), the percentage off
    threshold (left out when null) and ``confirmed`` when it confirmed."""
    if not isinstance(row, dict):
        raise ValueError("an entry of workout_check is not an object")
    name = row.get("workout_name")
    name = _printable(name) if isinstance(name, str) and name else "unnamed"
    targets = row.get("targets", [])
    if not isinstance(targets, list) or not all(isinstance(t, dict) for t in targets):
        raise ValueError("targets is not a list of objects")
    ranges = [
        f"{_mss(_number(t['low_s_per_km'], 'low_s_per_km'))}-{_mss(_number(t['high_s_per_km'], 'high_s_per_km'))}"
        for t in targets
    ]
    parts = [
        f"  {_date(row['start_time'], zone)} {name}",
        f"{_mss(_number(row['counted_s'], 'counted_s'))} at {_tenths_pace(row['gap_pace_s_per_km'], 'gap_pace_s_per_km')}",
        f"target {', '.join(ranges)}" if ranges else "no speed target",
    ]
    if row.get("vs_threshold") is not None:
        parts.append(_percent_vs_threshold(row["vs_threshold"]))
    confirmed = row.get("confirmed", False)
    if not isinstance(confirmed, bool):
        raise ValueError("confirmed is not true or false")
    if confirmed:
        parts.append("confirmed")
    return "  ".join(parts)


def _workout_check_lines(det: dict, zone: ZoneInfo) -> list[str]:
    """The header and one line per ``workout_check`` row, newest first as served; none when the list
    is empty or absent (an API from before F043)."""
    rows = det.get("workout_check") or []
    if not isinstance(rows, list):
        raise ValueError("workout_check is not a list")
    if not rows:
        return []
    parameters = det.get("parameters") if isinstance(det.get("parameters"), dict) else {}
    served = parameters.get("workout_check_days")
    days = DEFAULT_WORKOUT_CHECK_DAYS if served is None else _number(served, "workout_check_days")
    served = parameters.get("confirm_tolerance")
    tolerance = DEFAULT_CONFIRM_TOLERANCE if served is None else _number(served, "confirm_tolerance")
    header = WORKOUT_CHECK_HEADER.format(days=f"{days:g}", tolerance=f"{tolerance * 100:g}")
    return [header] + [_workout_check_line(row, zone) for row in rows]


def _threshold_lines(body: dict, zone: ZoneInfo) -> list[str]:
    """The threshold pace lines of a ``GET /state`` body."""
    found = [d for d in body["determinants"] if isinstance(d, dict) and d.get("name") == DETERMINANT]
    if not found:
        raise ValueError(f"no {DETERMINANT} determinant")
    det = found[0]
    efforts = det["efforts"]
    excluded = det["excluded"]
    if not isinstance(efforts, list) or not isinstance(excluded, list):
        raise ValueError("efforts or excluded is not a list")
    if not all(isinstance(row, dict) for row in [*efforts, *excluded]):
        raise ValueError("an entry of efforts or excluded is not an object")

    minimums = _workout_minimums(det.get("parameters"))
    estimate = det["estimate"]
    if estimate is not None:
        lines = [_estimate_line(det, estimate, efforts, zone)]
        if det["short_races_only"] is True:
            lines.append(SHORT_RACES_LINE)
    else:
        reason = det["unavailable"]
        if not isinstance(reason, str):
            raise ValueError("no estimate and no unavailable reason")
        if reason in UNAVAILABLE_LINES:
            lines = [UNAVAILABLE_LINES[reason].format(**minimums)]
        else:
            lines = [f"Threshold pace unavailable: {_printable(reason)}."]
    lines += _b_line(det, body)
    shares = weights([_number(effort["gain"], "gain") for effort in efforts])
    lines += [_effort_line(effort, share, zone) for effort, share in zip(efforts, shares, strict=True)]
    lines += [_excluded_line(row, minimums, zone) for row in excluded]
    lines += _workout_check_lines(det, zone)
    return lines


def state(
    as_of: str | None = typer.Option(
        None,
        "--as-of",
        help="The date (YYYY-MM-DD, in the athlete's timezone) or date-time with zone to estimate at; "
        "default now.",
    ),
) -> None:
    """Show threshold pace, the endurance exponent, critical speed, running economy and durability,
    with what each used and left out.

    Threshold pace is set by your tagged races of 20 minutes to 2 hours, each converted along
    Riegel's line to the pace you could hold for 60 minutes, with one b for every race (the fitted
    endurance exponent when it is at least 1 and medium or high, else the population 1.06; a line
    says which and why). Each race prints its pace as run and at 60 minutes.

    Threshold workouts are listed beside it; only races enter its value. A run is a threshold
    workout when it is tagged Training in Garmin Connect or its workout name is listed in the API's
    threshold_workout_names. Only its work reps count: a work step with a target, held for at least
    4:50, within 10 % of the workout's fastest such rep; they must sum to at least 9:50. Warm-ups,
    recovery steps, cool-downs and shorter reps never count. A workout within 3 % of the threshold
    before it confirms it: the value stays, the error narrows so the next race moves it less, and
    the label never rises (only a race raises it). The workouts of the last 42 days are listed
    with their counted time, pace, step targets, how far off threshold they ran and whether they
    confirmed.

    Each race used shows its weight: its share of today's estimate. The 80 % interval covers
    race-to-race scatter, not a biased input: a race read wrongly (one not run all-out) moves the
    estimate and the interval together.

    Then the endurance exponent b, the slope of race time on distance, fitted to your tagged races of
    the last 1095 days (the population 1.06 until three races span a twofold distance, a race in
    the last 182 days of the window counted by its fading weight), with each race used and
    excluded. A race run while your fitness had fallen more than 30 % in the four weeks before it
    is left out. A race's age is counted to the second as elapsed time, so it leaves the window 1095
    days on at the clock time it started, an hour off across a daylight-saving change: with no
    --as-of, a race on its last day can be in this morning and out this evening.

    Then critical speed (CS) and D', fitted to the best grade-adjusted stretches of 2 to 20 minutes
    in your runs of the last 90 days, one run per length, tagged or not (a declared resting capture
    is left out): no stretch spans a pause over 10 s. A stretch beaten by a longer, faster one is
    dropped. CS is labelled by the short races (30 minutes or less) among the stretches kept: none
    low, one medium, two or more high, unless none of them fills a stretch of 5 minutes or less:
    then medium, and a line says the label is held there and what would lift it. A low fit says it
    likely reads slow, since training stretches are rarely all-out, and that one short race (30
    minutes or less, tagged Race, with its stretch kept) would raise the label. When
    critical speed reads 1 s/km or more slower than threshold pace, a note says by how much: it
    normally reads a little faster. Each stretch is listed, kept or dropped, with the sessions left
    out.

    Then one Economy line: the median weekly efficiency (EF) of your running at 4:45-5:15/km
    grade-adjusted over the last 6 weeks, from 3 valued weeks on (low with 3 or 4, medium with 5 or
    6), and its trend with the three weekly checks against the 6 weeks before, n/a where one is
    missing. With fewer than 3 valued weeks it says not enough easy-pace running lately.

    Last, one Durability line (emerging, always low): the median late-run fade of your long runs
    (90 minutes or more, not tagged Race) over the last 12 weeks, in percent, from 3 runs on, and
    its trend with the three weekly checks against the 12 weeks before, n/a where one is missing.
    A long run whose saved row is on older rules counts as not filled; runcoach response fill
    refills it. With fewer than 3 runs it says not enough long runs lately.

    This is the training state; for whether the API is running, see runcoach status.
    """
    cfg = config.load_config()
    try:
        resp: httpx.Response = get_state(cfg.api_url, as_of)
    except ApiUnreachableError:
        raise _fail(
            f"could not reach API at {cfg.api_url}. Is it running? Start it with `runcoach-api`."
        ) from None
    if resp.status_code != 200:
        raise _fail(f"API returned {resp.status_code}: {_printable(resp.text[:ERROR_TEXT_CHARS])}")
    try:
        lines = render(resp.json())
    except (
        json.JSONDecodeError,
        KeyError,
        TypeError,
        ValueError,
        ZoneInfoNotFoundError,
        OverflowError,
        OSError,
    ) as exc:
        raise _fail(f"the API's response could not be understood: {_printable(str(exc))}") from None
    for line in lines:
        _write_utf8(line)
