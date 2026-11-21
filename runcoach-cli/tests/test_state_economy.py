"""``runcoach state``: the Economy line after the critical speed block (F039 AC2's line and AC9).

Every test runs the real command against ``install_mock_client``'s fake API, with bodies built by
hand and shaped as the API's ``RunningEconomyDeterminant`` serves them. The threshold entry is the
unavailable one and no ``riegel_exponent`` or ``critical_speed`` entry is served unless a test says
so, so the output is the threshold line, the two older-API lines, the Economy line and then the
durability older-API line (no ``durability`` entry is served). The
lines compared are F039 reference section 5's, written from its text; AC9's figures are the
athlete's 2026-11-20 row of that reference's section 6 (1.364 from 3 of 6 weeks, checks +0.024,
-0.013, +0.037).

Rounding: the value prints at 2 decimals and the checks at 3 (the athlete's ruling of 2026-11-21),
each as Python's float formatting gives it (no half-up rule is ruled for EF), so 1.365, stored as
1.36499..., prints 1.36, -0.0005 prints -0.001 and 0.0225, stored as 0.02249..., prints +0.022;
a value that prints as zero prints ``0.00`` and a check ``0.000``, never signed.

The adversarial table (the forms fed to each field the line reads, and what each gives):

| field | form | result |
|---|---|---|
| ``estimate.value`` | 0.0, -0.0 | ``Economy 0.00 EF`` (never ``-0.00``) |
| ``estimate.value`` | 1.365 | ``1.36`` (Python's float formatting) |
| ``estimate.value`` | a string, ``true`` | exit 1, the error line |
| ``estimate`` | null with ``unavailable`` null | exit 1 |
| ``estimate`` | served with ``unavailable`` set | exit 1 |
| ``estimate.confidence`` | ``high``, an unknown word | exit 1 (never ``high``, ruling R5) |
| ``trend.checks`` | three nulls | ``(n/a, n/a, n/a)`` |
| ``trend.checks`` | two items, a string item, not a list | exit 1 |
| ``trend.checks`` | -0.0004, 0.0004, 0.0, -0.0 | ``0.000`` |
| ``trend.checks`` | -0.0005 | ``-0.001`` |
| ``trend.checks`` | 0.018, 0.0225, 0.025 (the release demo's) | ``+0.018, +0.022, +0.025`` |
| ``trend.direction`` | each of the four words | printed as served |
| ``trend.direction`` | an unknown word | exit 1 |
| ``weeks_valued`` | 0 (too few) | ``0 of 6 weeks`` |
| ``weeks_valued`` | 6 | ``6 of 6 weeks`` |
| ``weeks_valued`` | 7, -1, 3.0, ``true``, null with an estimate | exit 1 |
| ``unavailable`` | each of the three | its line |
| ``unavailable`` | an unknown value | ``Economy unavailable: <value>.`` through ``_printable`` |
| ``band`` | missing, from > to, a string edge | exit 1 |
| the entry | absent, or not an object | ``ECONOMY_NOT_SERVED_LINE`` |
"""

from __future__ import annotations

import copy
import datetime
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from runcoach_cli.commands import state as state_module
from runcoach_cli.main import app

pytestmark = pytest.mark.usefixtures("prewritten_config")

runner = CliRunner()

THRESHOLD_UNAVAILABLE = {
    "name": "functional_threshold_pace",
    "estimate": None,
    "unavailable": "no_qualifying_effort",
    "trend": {"direction": "unknown", "rate": None},
    "error": None,
    "short_races_only": False,
    "efforts": [],
    "excluded": [],
    "parameters": {
        "typical_error": 0.025,
        "doubling_days": 42,
        "coverage": 0.8,
        "high_max_error": 0.025,
        "medium_max_error": 0.05,
        "short_race_s": 1800,
        "workout_min_active_s": 590,
        "workout_min_rep_s": 290,
        "workout_rep_band": 1.10,
    },
}

RIEGEL_OLDER_API_LINE = "Endurance exponent: not served by this API; update it and restart"
CS_OLDER_API_LINE = "Critical speed: not served by this API; update it and restart"
ECONOMY_OLDER_API_LINE = "Economy: not served by this API; update it and restart"
# The bodies here serve no durability entry, so every output ends with this line after the Economy
# line; the Durability line is test_state_durability.py's.
DURABILITY_OLDER_API_LINE = "Durability: not served by this API; update it and restart"

AC9_LINE = "Economy 1.36 EF at 4:45-5:15/km (low, 3 of 6 weeks), trend stable (+0.024, -0.013, +0.037)"


def _weeks(valued: dict[int, float]) -> list[dict[str, Any]]:
    """The 14 weeks W-13 .. W0 oldest first, W0 the week of Monday 2026-11-16; ``valued`` maps k to
    week W-k's EF."""
    w0 = datetime.date(2026, 11, 16)
    return [
        {"week_start": (w0 - datetime.timedelta(weeks=k)).isoformat(), "ef": valued.get(k)} for k in range(13, -1, -1)
    ]


def _economy(
    value: float = 1.364,
    confidence: str = "low",
    weeks_valued: int = 3,
    checks: list[float | None] | None = None,
    direction: str = "stable",
) -> dict[str, Any]:
    """A served entry with an estimate; AC9's figures unless given."""
    checks = [0.024, -0.013, 0.037] if checks is None else checks
    return {
        "name": "running_economy",
        "estimate": {"value": value, "unit": "ef", "confidence": confidence},
        "unavailable": None,
        "trend": {"direction": direction, "change": checks[0] if checks else None, "checks": checks},
        "weeks_valued": weeks_valued,
        "weeks": _weeks({2: 1.33, 1: 1.364, 0: 1.37}),
        "band": {"from_s_km": 285.0, "to_s_km": 315.0},
    }


def _unavailable(reason: str, weeks_valued: int | None = 2) -> dict[str, Any]:
    entry = _economy()
    entry.update(
        estimate=None,
        unavailable=reason,
        trend={"direction": "unknown", "change": None, "checks": [None, None, None]},
        weeks_valued=weeks_valued,
        weeks=[] if reason == "rows_unreadable" else _weeks({1: 1.33, 0: 1.35}),
    )
    return entry


def _body(economy: Any, *, first: bool = False) -> dict[str, Any]:
    determinants: list[Any] = [copy.deepcopy(THRESHOLD_UNAVAILABLE)]
    if economy is not None:
        if first:
            determinants.insert(0, copy.deepcopy(economy))
        else:
            determinants.append(copy.deepcopy(economy))
    return {
        "as_of": "2026-11-20T08:00:00Z",
        "timezone": "UTC",
        "determinants": determinants,
        "readiness": None,
        "gap_to_goal": None,
    }


def _serve(install_mock_client, body: Any) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/state"
        return httpx.Response(200, json=body)

    install_mock_client(handler)


def _all_lines(install_mock_client, body: Any) -> list[str]:
    _serve(install_mock_client, body)
    result = runner.invoke(app, ["state"])
    assert result.exit_code == 0, result.output
    return result.stdout.splitlines()


def _economy_lines(install_mock_client, body: Any) -> list[str]:
    """The lines after the threshold line and the two older-API lines, without the durability
    older-API line that ends every output here; the command must exit 0."""
    lines = _all_lines(install_mock_client, body)
    assert lines[0].startswith("Threshold pace unavailable: "), "\n".join(lines)
    assert lines[1:3] == [RIEGEL_OLDER_API_LINE, CS_OLDER_API_LINE], "\n".join(lines)
    assert lines[-1] == DURABILITY_OLDER_API_LINE, "\n".join(lines)
    return lines[3:-1]


def _refused(install_mock_client, body: Any) -> None:
    """The command's error path: exit 1, nothing on stdout, no traceback."""
    _serve(install_mock_client, body)
    result = runner.invoke(app, ["state"])
    assert result.exit_code == 1, result.output
    assert result.stdout == ""
    assert "the API's response could not be understood" in result.stderr
    assert "Traceback" not in result.output
    assert isinstance(result.exception, SystemExit)


# --- the served line ----------------------------------------------------------------------------------


def test_ac9_the_economy_line(install_mock_client) -> None:
    """AC9: 1.364 from 3 of 6 weeks, checks +0.024, -0.013, +0.037, prints the reference's line."""
    assert _economy_lines(install_mock_client, _body(_economy())) == [AC9_LINE]


def test_ac9_a_delta_that_rounds_to_zero_prints_0_000(install_mock_client) -> None:
    """-0.0004 and 0.0004 print ``0.000``, never ``-0.000`` or ``+0.000``; -0.0005 prints ``-0.001``
    as Python's float formatting gives it."""
    entry = _economy(checks=[-0.0004, 0.0004, -0.0005])
    assert _economy_lines(install_mock_client, _body(entry)) == [
        "Economy 1.36 EF at 4:45-5:15/km (low, 3 of 6 weeks), trend stable (0.000, 0.000, -0.001)"
    ]
    entry = _economy(checks=[0.0, -0.0, 0.02])
    assert _economy_lines(install_mock_client, _body(entry)) == [
        "Economy 1.36 EF at 4:45-5:15/km (low, 3 of 6 weeks), trend stable (0.000, 0.000, +0.020)"
    ]


def test_the_checks_print_at_three_decimals_the_release_demo_case(install_mock_client) -> None:
    """The athlete's ruling of 2026-11-21 ("One more decimal"): the release demo's checks 0.018,
    0.0225 and 0.025 printed ``(+0.02, +0.02, +0.03)`` beside ``stable``; at 3 decimals 0.018 prints
    +0.018, under the 0.02 the trend needs. 0.0225 is stored as 0.02249..., so Python's float
    formatting prints +0.022 (pinned as printed, not rounded half up). The level keeps 2 decimals."""
    entry = _economy(value=1.34, confidence="medium", weeks_valued=5, checks=[0.018, 0.0225, 0.025])
    assert _economy_lines(install_mock_client, _body(entry)) == [
        "Economy 1.34 EF at 4:45-5:15/km (medium, 5 of 6 weeks), trend stable (+0.018, +0.022, +0.025)"
    ]


def test_ac9_a_null_check_prints_n_a(install_mock_client) -> None:
    """A null check prints ``n/a``: one null (W-2's prior short) and all three."""
    entry = _economy(confidence="medium", weeks_valued=5, checks=[0.026, 0.026, None], direction="unknown", value=1.34)
    assert _economy_lines(install_mock_client, _body(entry)) == [
        "Economy 1.34 EF at 4:45-5:15/km (medium, 5 of 6 weeks), trend unknown (+0.026, +0.026, n/a)"
    ]
    entry = _economy(checks=[None, None, None], direction="unknown")
    assert _economy_lines(install_mock_client, _body(entry)) == [
        "Economy 1.36 EF at 4:45-5:15/km (low, 3 of 6 weeks), trend unknown (n/a, n/a, n/a)"
    ]


@pytest.mark.parametrize("direction", ["improving", "stable", "declining", "unknown"])
def test_each_trend_word_prints_as_served(install_mock_client, direction: str) -> None:
    lines = _economy_lines(install_mock_client, _body(_economy(direction=direction)))
    assert lines == [f"Economy 1.36 EF at 4:45-5:15/km (low, 3 of 6 weeks), trend {direction} (+0.024, -0.013, +0.037)"]


@pytest.mark.parametrize(
    ("value", "printed"),
    [(1.365, "1.36"), (1.3651, "1.37"), (0.0, "0.00"), (-0.0, "0.00"), (1.4, "1.40")],
)
def test_the_value_prints_at_two_decimals(install_mock_client, value: float, printed: str) -> None:
    """1.365 is stored as 1.36499..., so it prints 1.36: pinned so a change of rounding is seen."""
    lines = _economy_lines(install_mock_client, _body(_economy(value=value)))
    assert lines == [f"Economy {printed} EF at 4:45-5:15/km (low, 3 of 6 weeks), trend stable (+0.024, -0.013, +0.037)"]


def test_six_of_six_weeks_reads_medium(install_mock_client) -> None:
    entry = _economy(confidence="medium", weeks_valued=6)
    assert _economy_lines(install_mock_client, _body(entry)) == [
        "Economy 1.36 EF at 4:45-5:15/km (medium, 6 of 6 weeks), trend stable (+0.024, -0.013, +0.037)"
    ]


def test_the_band_prints_from_the_entry(install_mock_client) -> None:
    """The band is read from the entry's ``band``, both edges through the CLI's pace rounding (half
    up), with no ``/km`` inside the range."""
    entry = _economy()
    entry["band"] = {"from_s_km": 279.5, "to_s_km": 320.4}
    assert _economy_lines(install_mock_client, _body(entry))[0].startswith("Economy 1.36 EF at 4:40-5:20/km (low,")


# --- the unavailable lines --------------------------------------------------------------------------------


def test_ac2_too_few_weeks_prints_the_weeks_valued(install_mock_client) -> None:
    """AC2: 2 valued weeks of W-5 .. W0."""
    assert _economy_lines(install_mock_client, _body(_unavailable("too_few_weeks", 2))) == [
        "Economy: not enough easy-pace running lately (2 of 6 weeks)"
    ]


@pytest.mark.parametrize("valued", [1, 0])
def test_one_of_six_weeks_reads_the_same(install_mock_client, valued: int) -> None:
    """``1 of 6 weeks`` and ``0 of 6 weeks`` read as ``2 of 6 weeks`` does (a store without the saved
    rows serves 0)."""
    assert _economy_lines(install_mock_client, _body(_unavailable("too_few_weeks", valued))) == [
        f"Economy: not enough easy-pace running lately ({valued} of 6 weeks)"
    ]


def test_estimate_not_finite_prints_not_computable(install_mock_client) -> None:
    entry = _unavailable("estimate_not_finite", 4)
    entry["weeks"][-1]["ef"] = None
    assert _economy_lines(install_mock_client, _body(entry)) == ["Economy: not computable (a value is not finite)"]


def test_rows_unreadable_prints_saved_rows_unreadable(install_mock_client) -> None:
    """Under ``rows_unreadable`` the entry serves ``weeks`` empty and ``weeks_valued`` null."""
    entry = _unavailable("rows_unreadable", None)
    assert entry["weeks"] == [] and entry["weeks_valued"] is None
    assert _economy_lines(install_mock_client, _body(entry)) == ["Economy: saved rows unreadable"]


def test_an_unknown_unavailable_value_prints_as_served(install_mock_client) -> None:
    entry = _unavailable("new\x1breason\nEconomy 9.99 EF", None)
    assert _economy_lines(install_mock_client, _body(entry)) == ["Economy unavailable: new?reason?Economy 9.99 EF."]


def test_an_api_without_the_entry_prints_not_served(install_mock_client) -> None:
    """A body with no ``running_economy`` entry (an API from before it) ends with the not-served
    line and exits 0; an entry that is not an object is not a ``running_economy`` entry."""
    assert state_module.ECONOMY_NOT_SERVED_LINE == ECONOMY_OLDER_API_LINE
    assert _economy_lines(install_mock_client, _body(None)) == [ECONOMY_OLDER_API_LINE]
    assert _economy_lines(install_mock_client, _body("running_economy")) == [ECONOMY_OLDER_API_LINE]


# --- its place --------------------------------------------------------------------------------------------


def _cs_unavailable() -> dict[str, Any]:
    """A served ``critical_speed`` entry with no run in its window."""
    return {
        "name": "critical_speed",
        "estimate": None,
        "unavailable": "no_candidate_runs",
        "trend": {"direction": "unknown", "rate": None},
        "d_prime": None,
        "d_prime_not_positive": None,
        "label_held_at_medium": None,
        "error_m_per_s": None,
        "t_multiplier": None,
        "far_off_excess_s_per_km": None,
        "stretches": [],
        "excluded": [],
        "parameters": {
            "window_days": 90,
            "far_off_s_per_km": 4,
            "min_stretches": 3,
            "max_shortest_s": 300,
            "min_longest_s": 720,
        },
    }


def test_the_economy_line_follows_the_critical_speed_lines(install_mock_client) -> None:
    """The entry is read by name: served first in ``determinants``, its line still prints after the
    critical speed block (and before the durability line)."""
    body = _body(_economy(), first=True)
    body["determinants"].append(_cs_unavailable())
    lines = _all_lines(install_mock_client, body)
    assert lines[1:] == [
        RIEGEL_OLDER_API_LINE,
        "Critical speed unavailable: no run in the 90 days to 2026-11-20 could be read",
        AC9_LINE,
        DURABILITY_OLDER_API_LINE,
    ], "\n".join(lines)


def test_help_and_docstring_name_the_economy_line() -> None:
    result = runner.invoke(app, ["state", "--help"])
    assert result.exit_code == 0, result.output
    assert "economy" in " ".join(result.stdout.split()).lower()
    assert "``Economy 1.36 EF at 4:45-5:15/km" in " ".join((state_module.__doc__ or "").split())


# --- a malformed entry ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "breaks",
    [
        pytest.param(lambda e: e["estimate"].update(value="1.36"), id="value_a_string"),
        pytest.param(lambda e: e["estimate"].update(value=True), id="value_true"),
        pytest.param(lambda e: e["estimate"].update(value=None), id="value_null"),
        pytest.param(lambda e: e.update(estimate=None), id="estimate_and_unavailable_null"),
        pytest.param(lambda e: e.update(unavailable="too_few_weeks"), id="estimate_with_unavailable"),
        pytest.param(lambda e: e["estimate"].update(confidence="high"), id="confidence_high"),
        pytest.param(lambda e: e["estimate"].update(confidence="certain"), id="confidence_unknown"),
        pytest.param(lambda e: e.update(estimate="1.36"), id="estimate_not_an_object"),
        pytest.param(lambda e: e["trend"].update(checks=[0.024, -0.013]), id="two_checks"),
        pytest.param(lambda e: e["trend"].update(checks=[0.024, "-0.013", 0.037]), id="check_a_string"),
        pytest.param(lambda e: e["trend"].update(checks=[0.024, True, 0.037]), id="check_true"),
        pytest.param(lambda e: e["trend"].update(checks="0.024"), id="checks_not_a_list"),
        pytest.param(lambda e: e["trend"].pop("checks"), id="checks_missing"),
        pytest.param(lambda e: e["trend"].update(direction="rising"), id="direction_unknown"),
        pytest.param(lambda e: e.update(trend=None), id="trend_null"),
        pytest.param(lambda e: e.update(weeks_valued=7), id="weeks_valued_7"),
        pytest.param(lambda e: e.update(weeks_valued=-1), id="weeks_valued_negative"),
        pytest.param(lambda e: e.update(weeks_valued=3.0), id="weeks_valued_a_float"),
        pytest.param(lambda e: e.update(weeks_valued=True), id="weeks_valued_true"),
        pytest.param(lambda e: e.update(weeks_valued=None), id="weeks_valued_null_with_an_estimate"),
        pytest.param(lambda e: e.pop("band"), id="band_missing"),
        pytest.param(lambda e: e.update(band={"from_s_km": 315.0, "to_s_km": 285.0}), id="band_from_after_to"),
        pytest.param(lambda e: e.update(band={"from_s_km": "285", "to_s_km": 315.0}), id="band_edge_a_string"),
        pytest.param(
            lambda e: e.update(estimate=None, unavailable="too_few_weeks", weeks_valued=None),
            id="too_few_weeks_without_a_count",
        ),
        pytest.param(
            lambda e: e.update(estimate=None, unavailable="too_few_weeks", weeks_valued="2"),
            id="too_few_weeks_count_a_string",
        ),
        pytest.param(lambda e: e.update(estimate=None, unavailable=7), id="unavailable_not_a_string"),
    ],
)
def test_a_malformed_economy_entry_exits_1_without_a_traceback(install_mock_client, breaks) -> None:
    entry = _economy()
    breaks(entry)
    _refused(install_mock_client, _body(entry))
