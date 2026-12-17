"""``runcoach state``: the converted threshold block (F043 AC8, the CLI half; reference sections 4
and 5).

Every test runs the real command against ``install_mock_client``'s fake API, with bodies shaped as
the API's ``ThresholdDeterminant`` serves them since F043: races only in ``efforts``, each with its
60-minute ``held_pace_s_per_km``; ``b_used``, ``b_source`` and ``b_fallback_reason``;
``confidence_capped`` and ``confidence_from_error``; ``confirmations``; ``workout_check``. The
expected lines are written from the task's and the reference's examples, not from the command:

- the heading names the served label and, when the cap lowered it, the label the error alone gives;
- each race prints its GAP pace as run and at 60 minutes, to a tenth of a second;
- one b line: ``b 1.0391 (fitted, high)`` or ``b 1.06 (population: <why>)``;
- one line per listed workout, newest first, as reference section 4 prints it:
  ``  2026-11-20 Goal Pace Run  20:00 at 4:26.8/km  target 4:24-4:36  3.0 % slower than threshold``.

The bodies serve no ``critical_speed``, ``running_economy`` or ``durability`` entry, so every output
ends with ``TAIL``; a body with no ``riegel_exponent`` entry prints its older-API line.
"""

from __future__ import annotations

import copy
import json
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from runcoach_cli.main import app

pytestmark = pytest.mark.usefixtures("prewritten_config")

runner = CliRunner()

RIEGEL_OLDER_API_LINE = "Endurance exponent: not served by this API; update it and restart"
TAIL = [
    "Critical speed: not served by this API; update it and restart",
    "Economy: not served by this API; update it and restart",
    "Durability: not served by this API; update it and restart",
]

PARAMETERS = {
    "typical_error": 0.025,
    "doubling_days": 42,
    "coverage": 0.8,
    "high_max_error": 0.025,
    "medium_max_error": 0.05,
    "short_race_s": 1800,
    "workout_min_active_s": 590,
    "workout_min_rep_s": 290,
    "workout_rep_band": 1.10,
    "held_s": 3600,
    "band_min_s": 1200,
    "band_max_s": 7200,
    "population_b": 1.06,
    "confirm_tolerance": 0.03,
    "confirm_noise_factor": 4,
    "workout_check_days": 42,
}

# The reference section 4 example: the Goal Pace Run of 2026-11-20, 20:00 counted at 266.8 s/km,
# its step target 4:23.9-4:36.4, 2.96 % slower than the served 4:19.2.
GOAL_PACE_LINE = "  2026-11-20 Goal Pace Run  20:00 at 4:26.8/km  target 4:24-4:36  3.0 % slower than threshold"


def _race(session_id: str, start: str, duration_s: float, gap: float, held: float | None, gain: float) -> dict[str, Any]:
    """A race as ``ThresholdEffort`` serves it since F043; ``held`` None leaves the key out (an API
    from before the conversion)."""
    row = {
        "session_id": session_id,
        "start_time": start,
        "kind": "race",
        "duration_s": duration_s,
        "gap_pace_s_per_km": gap,
        "gap_coverage": 1.0,
        "gps_degraded_fraction": 0.0,
        "gain": gain,
    }
    if held is not None:
        row["held_pace_s_per_km"] = held
    return row


def _check(
    session_id: str,
    start: str,
    name: str | None,
    counted_s: float,
    gap: float,
    targets: list[tuple[float, float]],
    confirmed: bool,
    vs: float | None,
) -> dict[str, Any]:
    """A row of ``workout_check``."""
    return {
        "session_id": session_id,
        "start_time": start,
        "workout_name": name,
        "counted_s": counted_s,
        "gap_pace_s_per_km": gap,
        "targets": [{"low_s_per_km": low, "high_s_per_km": high} for low, high in targets],
        "confirmed": confirmed,
        "vs_threshold": vs,
    }


def _entry(**changes: Any) -> dict[str, Any]:
    """The threshold entry: two races (a 5K and the 2026-11-29 half), b 1.0391 fitted, ``high`` not
    capped, no workout."""
    entry = {
        "name": "functional_threshold_pace",
        "estimate": {
            "value": 259.1734,
            "unit": "s/km",
            "interval": {"low": 252.4, "high": 266.1},
            "confidence": "high",
            "provisional": False,
        },
        "unavailable": None,
        "trend": {"direction": "unknown", "rate": None},
        "error": 0.0221,
        "short_races_only": False,
        "b_used": 1.0391,
        "b_source": "fitted",
        "b_fallback_reason": None,
        "confidence_capped": False,
        "confidence_from_error": "high",
        "efforts": [
            _race("s-5k", "2026-10-26T15:00:00Z", 1220.0, 252.4, 262.9, 1.0),
            _race("s-half", "2026-11-29T15:00:00Z", 5496.5, 264.4, 260.2, 0.8),
        ],
        "excluded": [],
        "confirmations": [],
        "workout_check": [],
        "parameters": dict(PARAMETERS),
    }
    entry.update(changes)
    return entry


def _riegel(value: float = 1.0391, confidence: str = "high") -> dict[str, Any]:
    """A fitted ``riegel_exponent`` entry with one race listed (the API refuses none); only its
    estimate's label is read by the threshold block."""
    race = {
        "session_id": "s-half",
        "start_time": "2026-11-29T15:00:00Z",
        "duration_s": 5496.5,
        "distance_m": 20790.0,
        "gap_pace_s_per_km": 264.4,
        "gap_equivalent_m": 20788.0,
        "gap_coverage": 1.0,
        "gps_degraded_fraction": 0.0,
        "weight": 1.0,
        "fitness_before": 50.0,
        "fitness_earlier": 50.0,
        "fitness_drop": 0.0,
        "fitness_provisional": False,
        "fitness_after_gap": False,
        "residual": None,
    }
    return {
        "name": "riegel_exponent",
        "estimate": {
            "value": value,
            "unit": "1",
            "interval": {"low": value - 0.01, "high": value + 0.01},
            "confidence": confidence,
            "provisional": False,
        },
        "unavailable": None,
        "trend": {"direction": "unknown", "rate": None},
        "error": 0.004,
        "t_multiplier": 1.885618,
        "population_default": False,
        "below_one": False,
        "efforts": [race],
        "excluded": [],
        "parameters": {
            "window_days": 1095,
            "fade_days": 182,
            "min_races": 3,
            "min_spread": 2.0,
            "fitness_drop": 0.30,
            "fitness_lookback_days": 28,
            "population_b": 1.06,
            "population_error": 0.05,
            "coverage": 0.8,
            "high_max_error": 0.02,
            "medium_max_error": 0.04,
        },
    }


def _body(entry: dict[str, Any], riegel: dict[str, Any] | None = None) -> dict[str, Any]:
    determinants = [copy.deepcopy(entry)]
    if riegel is not None:
        determinants.append(copy.deepcopy(riegel))
    return {
        "as_of": "2026-12-03T08:00:00Z",
        "timezone": "UTC",
        "determinants": determinants,
        "readiness": None,
        "gap_to_goal": None,
    }


def _lines(install_mock_client, body: dict[str, Any]) -> list[str]:
    """The threshold block's lines: the output up to the endurance exponent block; exit 0."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/state"
        return httpx.Response(200, json=body)

    install_mock_client(handler)
    result = runner.invoke(app, ["state"])
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    print(result.stdout)
    assert lines[-len(TAIL) :] == TAIL, result.stdout
    end = next(i for i, line in enumerate(lines) if line.startswith("Endurance exponent"))
    return lines[:end]


def test_workout_check_line_matches_the_reference_example(install_mock_client) -> None:
    """Reference section 4's line, exactly: 266.8 s/km prints 4:26.8, the target 263.9-276.4 prints
    4:24-4:36 (whole seconds, rounded half up) and 0.0296 prints 3.0 % slower. Then the same workout
    confirmed, a second target joined with ``, ``, a faster one and one at threshold."""
    entry = _entry(
        workout_check=[
            _check("w-gp", "2026-11-20T15:00:00Z", "Goal Pace Run", 1200.0, 266.8, [(263.9, 276.4)], False, 0.0296)
        ]
    )
    lines = _lines(install_mock_client, _body(entry))
    assert lines[-1] == GOAL_PACE_LINE, "\n".join(lines)
    assert lines.count(GOAL_PACE_LINE) == 1

    entry["workout_check"] = [
        _check("w-3", "2026-11-28T15:00:00Z", "Progression Run", 1500.0, 255.04, [(263.9, 276.4), (233.0, 245.0)], True, -0.0159),
        _check("w-2", "2026-11-25T15:00:00Z", "Threshold Run", 600.0, 259.17, [(250.0, 260.0)], True, 0.00004),
        entry["workout_check"][0],
    ]
    lines = _lines(install_mock_client, _body(entry))
    assert lines[-3:] == [
        (
            "  2026-11-28 Progression Run  25:00 at 4:15.0/km  target 4:24-4:36, 3:53-4:05  1.6 % faster than "
            "threshold  confirmed"
        ),
        "  2026-11-25 Threshold Run  10:00 at 4:19.2/km  target 4:10-4:20  0.0 % from threshold  confirmed",
        GOAL_PACE_LINE,
    ], "\n".join(lines)
    # A header names the window and what the workouts do, once, before the first.
    assert lines[-4] == "Threshold workouts of the last 42 days (one within 3 % of the threshold before it confirms it, so the next race moves it less; only races set it; each % is against the threshold above):"


def test_workout_line_without_a_speed_target(install_mock_client) -> None:
    """A workout with no speed target prints ``no speed target``; a null ``vs_threshold`` (the
    estimate unavailable) leaves the percentage out; a null name prints ``unnamed``."""
    entry = _entry(
        workout_check=[_check("w-hr", "2026-11-20T15:00:00Z", None, 1200.0, 266.8, [], False, None)],
    )
    lines = _lines(install_mock_client, _body(entry))
    assert lines[-1] == "  2026-11-20 unnamed  20:00 at 4:26.8/km  no speed target", "\n".join(lines)

    entry["workout_check"][0].update(workout_name="Goal Pace Run", vs_threshold=0.0296)
    lines = _lines(install_mock_client, _body(entry))
    assert lines[-1] == "  2026-11-20 Goal Pace Run  20:00 at 4:26.8/km  no speed target  3.0 % slower than threshold"

    # A target or a vs_threshold that is not a number is refused, not printed.
    for bad in ({"targets": [{"low_s_per_km": "4:24", "high_s_per_km": 276.4}]}, {"vs_threshold": "3 %"}):
        broken = _body(_entry(workout_check=[{**entry["workout_check"][0], **bad}]))
        install_mock_client(lambda request, body=broken: httpx.Response(200, json=body))
        result = runner.invoke(app, ["state"])
        assert result.exit_code == 1, bad
        assert "the API's response could not be understood" in result.stderr


def test_race_line_shows_pace_as_run_and_at_60_minutes(install_mock_client) -> None:
    """The half of 2026-11-29: timer 5496.5 s prints 1:31:37, GAP 264.4 as run 4:24.4 and its
    60-minute pace 260.2 4:20.2; the 5K converts slower (252.4 -> 262.9). A body from an API before
    the conversion (no ``held_pace_s_per_km``) prints the race as before, whole seconds, no arrow."""
    lines = _lines(install_mock_client, _body(_entry()))
    assert lines[2:4] == [
        "Race used 2026-10-26: 0:20:20, GAP 4:12.4/km -> 4:22.9/km at 60 min, gain 1.00, degraded GPS 0.0 %, weight 20 %",
        "Race used 2026-11-29: 1:31:37, GAP 4:24.4/km -> 4:20.2/km at 60 min, gain 0.80, degraded GPS 0.0 %, weight 80 %",
    ], "\n".join(lines)

    older = _entry()
    for effort in older["efforts"]:
        del effort["held_pace_s_per_km"]
    for key in ("b_used", "b_source", "b_fallback_reason", "confidence_capped", "confidence_from_error",
                "confirmations", "workout_check"):
        del older[key]
    lines = _lines(install_mock_client, _body(older))
    assert lines[1:] == [
        "Race used 2026-10-26: 0:20:20, GAP 4:12/km, gain 1.00, degraded GPS 0.0 %, weight 20 %",
        "Race used 2026-11-29: 1:31:37, GAP 4:24/km, gain 0.80, degraded GPS 0.0 %, weight 80 %",
    ], "\n".join(lines)


B_LINES = {
    "b_unavailable": "b 1.06 (population: the endurance exponent could not be read)",
    "population_default": "b 1.06 (population: b could not be fitted from the races)",
    "below_one": "b 1.06 (population: the fitted b reads below 1)",
    "low_confidence": "b 1.06 (population: the fitted b is labelled low)",
}


def test_b_line_names_fitted_or_the_fallback_reason(install_mock_client) -> None:
    """Fitted: ``b 1.0391 (fitted, high)``, the label read from the ``riegel_exponent`` entry served
    beside it (``fitted`` alone when none is served). Population: 1.06 with each fallback reason in
    words, an unknown reason as served. The line follows the heading and precedes the races, and
    prints when the estimate is unavailable too."""
    line = "Races converted to 60 minutes with b 1.0391 (fitted, high)"
    lines = _lines(install_mock_client, _body(_entry(), _riegel()))
    assert lines[1] == line, "\n".join(lines)
    assert lines[2].startswith("Race used 2026-10-26: ")
    lines = _lines(install_mock_client, _body(_entry(), _riegel(confidence="medium")))
    assert lines[1] == line.replace("high", "medium")
    no_riegel = _lines(install_mock_client, _body(_entry()))
    assert no_riegel[1] == "Races converted to 60 minutes with b 1.0391 (fitted)"
    assert RIEGEL_OLDER_API_LINE == "Endurance exponent: not served by this API; update it and restart"

    for reason, words in B_LINES.items():
        entry = _entry(b_used=1.06, b_source="population", b_fallback_reason=reason)
        assert _lines(install_mock_client, _body(entry))[1] == f"Races converted to 60 minutes with {words}", reason
    entry = _entry(b_used=1.06, b_source="population", b_fallback_reason="new_reason\x1b[2J")
    assert _lines(install_mock_client, _body(entry))[1] == "Races converted to 60 minutes with b 1.06 (population: new_reason?[2J)"

    unavailable = _entry(
        estimate=None, unavailable="no_qualifying_effort", error=None, efforts=[], confidence_from_error=None,
        b_used=1.06, b_source="population", b_fallback_reason="population_default",
    )
    lines = _lines(install_mock_client, _body(unavailable))
    assert lines[1] == "Races converted to 60 minutes with b 1.06 (population: b could not be fitted from the races)", "\n".join(lines)


def test_heading_shows_the_served_error(install_mock_client) -> None:
    """The heading prints the served ``error`` as a percent to one decimal, rounded half up, between
    the interval and the label, so a capped label's "the error alone reads ..." names a number the
    athlete can see. An older API's body without ``error``, a null error and a non-finite one print
    the heading without the clause."""
    lines = _lines(install_mock_client, _body(_entry()))
    assert lines[0] == (
        "Threshold pace 4:19/km (80 %: 4:12-4:26), error 2.2 %, high, from 2 races, the last on 2026-11-29"
    ), "\n".join(lines)

    capped = _entry(error=0.02595, confidence_capped=True, confidence_from_error="high")
    capped["estimate"]["confidence"] = "medium"
    assert _lines(install_mock_client, _body(capped))[0] == (
        "Threshold pace 4:19/km (80 %: 4:12-4:26), error 2.6 %, medium (the error alone reads high; only a race "
        "raises it), from 2 races, the last on 2026-11-29"
    )
    assert _lines(install_mock_client, _body(_entry(error=0.02249)))[0].startswith(
        "Threshold pace 4:19/km (80 %: 4:12-4:26), error 2.2 %, high,"
    )

    without = "Threshold pace 4:19/km (80 %: 4:12-4:26), high, from 2 races, the last on 2026-11-29"
    older = _entry()
    del older["error"]
    assert _lines(install_mock_client, _body(older))[0] == without
    assert _lines(install_mock_client, _body(_entry(error=None)))[0] == without

    for raw in ("NaN", "Infinity"):
        text = json.dumps(_body(_entry(error=0.5))).replace('"error": 0.5', f'"error": {raw}', 1)
        assert f'"error": {raw}' in text

        def handler(request: httpx.Request, text: str = text) -> httpx.Response:
            return httpx.Response(200, content=text.encode(), headers={"content-type": "application/json"})

        install_mock_client(handler)
        result = runner.invoke(app, ["state"])
        assert result.exit_code == 0, result.output
        assert result.stdout.splitlines()[0] == without, (raw, result.stdout)


def test_capped_label_is_explained(install_mock_client) -> None:
    """``confidence_capped`` true: the heading names the served label and the label the error alone
    gives, and that only a race raises it; false or absent: the label alone."""
    capped = _entry(confidence_capped=True, confidence_from_error="high")
    capped["estimate"]["confidence"] = "medium"
    lines = _lines(install_mock_client, _body(capped))
    assert lines[0] == (
        "Threshold pace 4:19/km (80 %: 4:12-4:26), error 2.2 %, medium (the error alone reads high; only a race "
        "raises it), from 2 races, the last on 2026-11-29"
    ), "\n".join(lines)

    lines = _lines(install_mock_client, _body(_entry()))
    assert lines[0] == "Threshold pace 4:19/km (80 %: 4:12-4:26), error 2.2 %, high, from 2 races, the last on 2026-11-29"
    # The heading counts races only: workouts confirm and are listed, never counted.
    listed = _entry(
        workout_check=[_check("w", "2026-12-01T15:00:00Z", "Goal Pace Run", 1200.0, 266.8, [], False, 0.03)],
        confirmations=[
            {"session_id": "w", "start_time": "2026-12-01T15:00:00Z", "workout_name": "Goal Pace Run",
             "gap_pace_s_per_km": 266.8, "confirmed": False, "off_by": 0.03, "label_before": "high"}
        ],
    )
    assert _lines(install_mock_client, _body(listed))[0].endswith("from 2 races, the last on 2026-11-29")


def test_outside_band_reads_20_minutes_to_2_hours(install_mock_client) -> None:
    """``outside_threshold_band`` reads "not 20 minutes to 2 hours long" (F043 AC2)."""
    entry = _entry(
        excluded=[
            {"session_id": "m", "start_time": "2025-11-02T15:00:00Z", "kind": "race", "admitted_by": None,
             "workout_name": None, "reason": "outside_threshold_band"}
        ]
    )
    lines = _lines(install_mock_client, _body(entry))
    assert lines[-1] == "Race excluded 2025-11-02: not 20 minutes to 2 hours long", "\n".join(lines)
    assert not any("20 to 60" in line for line in lines)


UNAVAILABLE_LINE = (
    "Threshold pace unavailable: no tagged race of 20 minutes to 2 hours. A race, not a workout, gives a "
    "threshold: mark a race or time trial as Race in Garmin Connect, then run runcoach sync tags --since <its "
    "date>. Threshold workouts (tagged Training, or with a workout name listed in the API's "
    "threshold_workout_names) confirm it once a race has set it, and are listed."
)


def test_unavailable_line_says_a_race_gives_a_threshold(install_mock_client) -> None:
    """No race: the line says a race, not a workout, gives a threshold, and a workout listed in the
    last 42 days still prints with no percentage."""
    entry = _entry(
        estimate=None, unavailable="no_qualifying_effort", error=None, efforts=[], confidence_from_error=None,
        b_used=1.06, b_source="population", b_fallback_reason="population_default",
        workout_check=[_check("w", "2026-11-20T15:00:00Z", "Goal Pace Run", 1200.0, 266.8, [(263.9, 276.4)], False, None)],
    )
    lines = _lines(install_mock_client, _body(entry))
    assert lines[0] == UNAVAILABLE_LINE, "\n".join(lines)
    assert lines[-1] == "  2026-11-20 Goal Pace Run  20:00 at 4:26.8/km  target 4:24-4:36"
    assert "20 to 60" not in lines[0]


SHORT_LINE = (
    "All races used are under 30 minutes: threshold is converted from short races only; a longer race (10K to "
    "half marathon) or time trial would check it."
)


def test_short_race_line_reads_converted(install_mock_client) -> None:
    """``short_races_only`` true: the warning says the value is converted from short races only, and
    no longer that it likely reads fast."""
    lines = _lines(install_mock_client, _body(_entry(short_races_only=True)))
    assert lines[1] == SHORT_LINE, "\n".join(lines)
    assert "likely reads fast" not in "\n".join(lines)
    assert SHORT_LINE not in _lines(install_mock_client, _body(_entry()))


def test_the_workout_header_reads_the_served_window(install_mock_client) -> None:
    """The header prints the served ``parameters.workout_check_days`` and falls back to 42 only when
    the key is absent (an API from before F043): a served 28 prints 28. The workout's line is the
    reference section 4 example, unchanged by the window."""
    row = _check("w-gp", "2026-11-20T15:00:00Z", "Goal Pace Run", 1200.0, 266.8, [(263.9, 276.4)], False, 0.0296)
    served = _entry(workout_check=[row], parameters={**PARAMETERS, "workout_check_days": 28})
    lines = _lines(install_mock_client, _body(served))
    assert lines[-2].startswith("Threshold workouts of the last 28 days ("), "\n".join(lines)
    assert lines[-1] == GOAL_PACE_LINE
    absent = {key: value for key, value in PARAMETERS.items() if key != "workout_check_days"}
    lines = _lines(install_mock_client, _body(_entry(workout_check=[row], parameters=absent)))
    assert lines[-2].startswith("Threshold workouts of the last 42 days ("), "\n".join(lines)
    assert lines[-1] == GOAL_PACE_LINE


def test_workout_check_header_reads_served_confirm_tolerance(install_mock_client) -> None:
    """The header's tolerance is the served ``parameters.confirm_tolerance`` printed with ``:g``: 0.05
    prints 5 %, the shipped 0.03 prints 3 % exactly (0.03 * 100 is 3.0000000000000004) and 0.035
    prints 3.5 %; an absent key falls back to 0.03, as the days fall back to 42."""
    row = _check("w-gp", "2026-11-20T15:00:00Z", "Goal Pace Run", 1200.0, 266.8, [(263.9, 276.4)], False, 0.0296)
    for served, words in ((0.05, "5 %"), (0.03, "3 %"), (0.035, "3.5 %")):
        entry = _entry(workout_check=[row], parameters={**PARAMETERS, "confirm_tolerance": served})
        lines = _lines(install_mock_client, _body(entry))
        assert f"(one within {words} of the threshold before it confirms it" in lines[-2], "\n".join(lines)
    absent = {key: value for key, value in PARAMETERS.items() if key != "confirm_tolerance"}
    lines = _lines(install_mock_client, _body(_entry(workout_check=[row], parameters=absent)))
    assert "(one within 3 % of the threshold before it confirms it" in lines[-2], "\n".join(lines)


def test_a_pace_on_a_half_tenth_rounds_up(install_mock_client) -> None:
    """A pace prints rounded half up to a tenth of a second. 250.25 and 250.75 s/km are exact binary
    fractions, so ``pace * 10`` lands exactly on .5: half up gives 4:10.3 and 4:10.8, half to even
    would give 4:10.2 and 4:10.8, so the first tells the two rules apart."""
    entry = _entry()
    entry["efforts"][0].update(gap_pace_s_per_km=250.25, held_pace_s_per_km=250.75)
    lines = _lines(install_mock_client, _body(entry))
    assert lines[2] == (
        "Race used 2026-10-26: 0:20:20, GAP 4:10.3/km -> 4:10.8/km at 60 min, gain 1.00, degraded GPS 0.0 %, "
        "weight 20 %"
    ), "\n".join(lines)
