"""``runcoach state``: the Durability line after the Economy line (F040 AC4 to AC6's lines).

Every test runs the real command against ``install_mock_client``'s fake API, with bodies built by
hand and shaped as the API's ``DurabilityDeterminant`` serves them. The threshold entry is the
unavailable one and no ``riegel_exponent``, ``critical_speed`` or ``running_economy`` entry is served
unless a test says so, so the output is the threshold line, the three older-API lines and then the
Durability line. The lines compared are F040 reference section 5's, written from its text. The
served example uses the athlete's figures of the planning re-measure (F040 reference section 6,
2026-11-16: 0.22 % from 4 runs, trend ``unknown``, every check null); the reference's
``(+1.2, n/a, n/a)`` is a format example, not the athlete's data.

Rounding: the fade prints at 1 decimal and the checks at 2 (the athlete's ruling of 2026-11-21),
each as Python's float formatting gives it, the checks signed, so 0.25 (exactly representable,
rounded half to even) prints ``0.2`` and -0.96 prints ``-0.96``; a value that prints as zero
prints ``0.0`` and a check ``0.00``, never signed.

The adversarial table (the forms fed to each field the line reads, and what each gives):

| field | form | result |
|---|---|---|
| ``estimate.value`` | -0.04, 0.04, 0.0, -0.0 | ``0.0`` (never ``-0.0``) |
| ``estimate.value`` | 0.25 | ``0.2`` (Python's float formatting) |
| ``estimate.value`` | -1.3 | ``-1.3`` (a negative fade prints its sign) |
| ``estimate.value`` | a string, ``true``, null | exit 1, the error line |
| ``estimate`` | null with ``unavailable`` null; served with ``unavailable`` set; not an object | exit 1 |
| ``estimate.confidence`` | ``medium`` | exit 1 (always ``low``, ruling R5) |
| ``not_filled`` | 0 | nothing inside the brackets |
| ``not_filled`` | 1, 3 | ``, 1 not filled``, ``, 3 not filled`` |
| ``not_filled`` | ``true``, 1.0, -1, a string, absent | exit 1 |
| ``runs_counted`` | 3, 4 with an estimate | ``3 long runs``, ``4 long runs`` |
| ``runs_counted`` | 0, 2, 3 under ``too_few_runs`` | ``(0 in 12 weeks)`` .. ``(3 in 12 weeks)`` as served |
| ``runs_counted`` | a string, ``true``, 2.0, -1 | exit 1 |
| ``emerging`` | true | ``emerging`` named in the brackets |
| ``emerging`` | false | the brackets without ``emerging`` (the route always serves true) |
| ``emerging`` | absent, null, the string ``"true"`` | exit 1 |
| ``trend.checks`` | three nulls | ``(n/a, n/a, n/a)`` |
| ``trend.checks`` | -0.004, 0.004, 0.0, -0.0 | ``0.00`` |
| ``trend.checks`` | -0.005 | ``-0.01`` (Python's float formatting of the double below -0.005) |
| ``trend.checks`` | -0.96 | ``-0.96``, not ``-1.0`` |
| ``trend.checks`` | a list of two, a string item, ``true``, not a list, absent | exit 1 |
| ``trend.direction`` | each of the four words | printed as served |
| ``trend.direction`` | an unknown word; ``trend`` null | exit 1 |
| ``unavailable`` | each of the four | its line |
| ``unavailable`` | ``run_fill`` with ``not_filled`` 0 | exit 1 (the route serves it only above 0) |
| ``unavailable`` | an unknown value | ``Durability unavailable: <value>.`` through ``_printable`` |
| ``unavailable`` | not a string with no estimate | exit 1 |
| the entry | absent, or not an object | ``DURABILITY_NOT_SERVED_LINE`` |
"""

from __future__ import annotations

import copy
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
DURABILITY_OLDER_API_LINE = "Durability: not served by this API; update it and restart"

AC4_LINE = "Durability 0.2 % late-run fade (low, emerging, 4 long runs in 12 weeks), trend unknown (n/a, n/a, n/a)"
UNKNOWN = {"direction": "unknown", "change": None, "checks": [None, None, None]}


def _runs(n: int) -> list[dict[str, Any]]:
    """``n`` qualifying runs, oldest first, as the entry lists them; the line never reads them."""
    return [
        {"session_id": f"s-{i}", "start_time": f"2026-11-{i + 1:02d}T15:00:00+00:00", "fade_pct": 0.2 + i / 100}
        for i in range(n)
    ]


def _durability(
    value: float = 0.22,
    runs_counted: int = 4,
    not_filled: int = 0,
    checks: list[float | None] | None = None,
    direction: str = "unknown",
) -> dict[str, Any]:
    """A served entry with an estimate; the athlete's 2026-11-16 figures unless given."""
    checks = [None, None, None] if checks is None else checks
    return {
        "name": "durability",
        "estimate": {"value": value, "unit": "percent", "confidence": "low"},
        "emerging": True,
        "unavailable": None,
        "not_filled": not_filled,
        "trend": {"direction": direction, "change": checks[0] if checks else None, "checks": checks},
        "runs_counted": runs_counted,
        "runs": _runs(runs_counted),
    }


def _unavailable(reason: str, *, runs_counted: int = 2, not_filled: int = 0, runs: int = 2) -> dict[str, Any]:
    entry = _durability()
    entry.update(
        estimate=None,
        unavailable=reason,
        not_filled=not_filled,
        trend=copy.deepcopy(UNKNOWN),
        runs_counted=runs_counted,
        runs=_runs(runs),
    )
    return entry


def _body(durability: Any, *, first: bool = False, economy: Any = None) -> dict[str, Any]:
    determinants: list[Any] = [copy.deepcopy(THRESHOLD_UNAVAILABLE)]
    if economy is not None:
        determinants.append(copy.deepcopy(economy))
    if durability is not None:
        if first:
            determinants.insert(0, copy.deepcopy(durability))
        else:
            determinants.append(copy.deepcopy(durability))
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


def _durability_lines(install_mock_client, body: Any) -> list[str]:
    """The lines after the threshold line and the three older-API lines; the command must exit 0."""
    lines = _all_lines(install_mock_client, body)
    assert lines[0].startswith("Threshold pace unavailable: "), "\n".join(lines)
    assert lines[1:4] == [RIEGEL_OLDER_API_LINE, CS_OLDER_API_LINE, ECONOMY_OLDER_API_LINE], "\n".join(lines)
    return lines[4:]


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


def test_ac4_the_durability_line(install_mock_client) -> None:
    """The athlete's 2026-11-16 level, 0.22 % from 4 runs with every check null, prints the
    reference's line."""
    assert _durability_lines(install_mock_client, _body(_durability())) == [AC4_LINE]


def test_ac6_one_not_filled_prints_inside_the_brackets(install_mock_client) -> None:
    """AC6: ``not_filled`` above zero prints after the run count, inside the brackets; 0 prints
    nothing there."""
    assert _durability_lines(install_mock_client, _body(_durability(value=2.0, not_filled=1))) == [
        "Durability 2.0 % late-run fade (low, emerging, 4 long runs in 12 weeks, 1 not filled), trend unknown "
        "(n/a, n/a, n/a)"
    ]
    assert _durability_lines(install_mock_client, _body(_durability(value=2.0, runs_counted=3, not_filled=3))) == [
        "Durability 2.0 % late-run fade (low, emerging, 3 long runs in 12 weeks, 3 not filled), trend unknown "
        "(n/a, n/a, n/a)"
    ]
    assert "not filled" not in _durability_lines(install_mock_client, _body(_durability(not_filled=0)))[0]


@pytest.mark.parametrize(
    ("value", "printed"),
    [(-0.04, "0.0"), (0.04, "0.0"), (0.0, "0.0"), (-0.0, "0.0"), (0.25, "0.2"), (-1.3, "-1.3"), (2.5, "2.5")],
)
def test_a_fade_that_rounds_to_zero_prints_0_0(install_mock_client, value: float, printed: str) -> None:
    """A fade that prints as zero prints ``0.0``, never ``-0.0``; 0.25 prints ``0.2`` as Python's
    float formatting gives it (pinned so a change of rounding is seen); a negative fade keeps its
    sign. The checks follow the same zero rule, signed."""
    lines = _durability_lines(install_mock_client, _body(_durability(value=value)))
    assert lines == [
        f"Durability {printed} % late-run fade (low, emerging, 4 long runs in 12 weeks), trend unknown (n/a, n/a, n/a)"
    ]
    entry = _durability(value=2.0, checks=[-0.004, 0.004, -0.005], direction="stable")
    assert _durability_lines(install_mock_client, _body(entry)) == [
        "Durability 2.0 % late-run fade (low, emerging, 4 long runs in 12 weeks), trend stable (0.00, 0.00, -0.01)"
    ]
    entry = _durability(value=2.0, checks=[0.0, -0.0, 1.2], direction="stable")
    assert _durability_lines(install_mock_client, _body(entry)) == [
        "Durability 2.0 % late-run fade (low, emerging, 4 long runs in 12 weeks), trend stable (0.00, 0.00, +1.20)"
    ]


def test_the_checks_print_at_two_decimals(install_mock_client) -> None:
    """The athlete's ruling of 2026-11-21 ("One more decimal"): a check of -0.96, under the 1.0
    the trend needs, printed -1.0 at 1 decimal; at 2 it prints -0.96. The fade keeps 1 decimal."""
    entry = _durability(value=2.0, checks=[-0.96, -0.96, -0.96], direction="stable")
    assert _durability_lines(install_mock_client, _body(entry)) == [
        "Durability 2.0 % late-run fade (low, emerging, 4 long runs in 12 weeks), trend stable (-0.96, -0.96, -0.96)"
    ]


def test_a_null_check_prints_n_a(install_mock_client) -> None:
    """A null check prints ``n/a``: one null (W-2's prior short), and all three (the athlete's)."""
    entry = _durability(value=3.0, checks=[-1.0, -1.4, None], direction="unknown")
    assert _durability_lines(install_mock_client, _body(entry)) == [
        "Durability 3.0 % late-run fade (low, emerging, 4 long runs in 12 weeks), trend unknown (-1.00, -1.40, n/a)"
    ]
    assert _durability_lines(install_mock_client, _body(_durability())) == [AC4_LINE]


@pytest.mark.parametrize(
    ("direction", "checks", "printed"),
    [
        ("improving", [-1.0, -1.4, -2.0], "(-1.00, -1.40, -2.00)"),
        ("declining", [1.0, 2.9, 1.0], "(+1.00, +2.90, +1.00)"),
        ("stable", [1.0, 2.9, 0.9], "(+1.00, +2.90, +0.90)"),
        ("unknown", [None, None, None], "(n/a, n/a, n/a)"),
    ],
)
def test_each_trend_word_prints_as_served(install_mock_client, direction: str, checks: list, printed: str) -> None:
    """AC7's three-check sets, each with its direction word."""
    lines = _durability_lines(install_mock_client, _body(_durability(value=2.0, checks=checks, direction=direction)))
    assert lines == [
        f"Durability 2.0 % late-run fade (low, emerging, 4 long runs in 12 weeks), trend {direction} {printed}"
    ]


def test_emerging_false_is_left_out_of_the_brackets(install_mock_client) -> None:
    """The route always serves ``emerging`` true; the line names it only when it is true."""
    entry = _durability()
    entry["emerging"] = False
    assert _durability_lines(install_mock_client, _body(entry)) == [
        "Durability 0.2 % late-run fade (low, 4 long runs in 12 weeks), trend unknown (n/a, n/a, n/a)"
    ]


# --- the unavailable lines --------------------------------------------------------------------------------


@pytest.mark.parametrize(("counted", "runs"), [(2, 2), (0, 0), (3, 3)])
def test_ac5_too_few_runs_prints_the_count(install_mock_client, counted: int, runs: int) -> None:
    """AC5: the count is ``runs_counted``, printed as served: 2; 0 (an empty store, or an ``as_of``
    before the calendar's first day, which serves an empty entry); 3, which the route never serves
    under this reason but which prints as served rather than being judged here."""
    entry = _unavailable("too_few_runs", runs_counted=counted, runs=runs)
    assert _durability_lines(install_mock_client, _body(entry)) == [
        f"Durability: not enough long runs lately ({counted} in 12 weeks)"
    ]


@pytest.mark.parametrize(("not_filled", "printed"), [(1, "1 long run"), (3, "3 long runs"), (2, "2 long runs")])
def test_ac6_run_fill_prints_singular_and_plural(install_mock_client, not_filled: int, printed: str) -> None:
    """AC6: the count is ``not_filled``, singular at 1."""
    entry = _unavailable("run_fill", runs_counted=2, not_filled=not_filled)
    assert _durability_lines(install_mock_client, _body(entry)) == [
        f"Durability: {printed} not filled; run runcoach response fill"
    ]


def test_not_finite_prints_not_computable(install_mock_client) -> None:
    """The entry serves ``runs`` with the non-finite fade null; the line reads none of them."""
    entry = _unavailable("estimate_not_finite", runs_counted=3, runs=3)
    entry["runs"][1]["fade_pct"] = None
    assert _durability_lines(install_mock_client, _body(entry)) == ["Durability: not computable (a value is not finite)"]


def test_rows_unreadable_prints_saved_rows_unreadable(install_mock_client) -> None:
    """Under ``rows_unreadable`` nothing is listed: ``runs`` empty and both counts 0."""
    entry = _unavailable("rows_unreadable", runs_counted=0, runs=0)
    assert entry["runs"] == []
    assert _durability_lines(install_mock_client, _body(entry)) == ["Durability: saved rows unreadable"]


def test_an_unknown_unavailable_value_prints_as_served(install_mock_client) -> None:
    entry = _unavailable("new\x1breason\nDurability 9.9 %")
    assert _durability_lines(install_mock_client, _body(entry)) == ["Durability unavailable: new?reason?Durability 9.9 %."]


def test_an_api_without_the_entry_prints_not_served(install_mock_client) -> None:
    """A body with no ``durability`` entry (an API from before it) ends with the not-served line and
    exits 0; an entry that is not an object is not a ``durability`` entry."""
    assert state_module.DURABILITY_NOT_SERVED_LINE == DURABILITY_OLDER_API_LINE
    assert _durability_lines(install_mock_client, _body(None)) == [DURABILITY_OLDER_API_LINE]
    assert _durability_lines(install_mock_client, _body("durability")) == [DURABILITY_OLDER_API_LINE]


# --- its place --------------------------------------------------------------------------------------------


ECONOMY = {
    "name": "running_economy",
    "estimate": {"value": 1.364, "unit": "ef", "confidence": "low"},
    "unavailable": None,
    "trend": {"direction": "stable", "change": 0.024, "checks": [0.024, -0.013, 0.037]},
    "weeks_valued": 3,
    "weeks": [],
    "band": {"from_s_km": 285.0, "to_s_km": 315.0},
}
ECONOMY_LINE = "Economy 1.36 EF at 4:45-5:15/km (low, 3 of 6 weeks), trend stable (+0.024, -0.013, +0.037)"


def test_the_durability_line_follows_the_economy_line(install_mock_client) -> None:
    """The entry is read by name: served first in ``determinants``, its line still prints last,
    after the Economy line."""
    body = _body(_durability(), first=True, economy=ECONOMY)
    lines = _all_lines(install_mock_client, body)
    assert lines[1:] == [RIEGEL_OLDER_API_LINE, CS_OLDER_API_LINE, ECONOMY_LINE, AC4_LINE], "\n".join(lines)


def test_help_and_docstring_name_the_durability_line() -> None:
    result = runner.invoke(app, ["state", "--help"])
    assert result.exit_code == 0, result.output
    assert "durability" in " ".join(result.stdout.split()).lower()
    assert "``Durability 0.2 % late-run fade" in " ".join((state_module.__doc__ or "").split())


# --- a malformed entry ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "breaks",
    [
        pytest.param(lambda e: e["estimate"].update(value="0.22"), id="value_a_string"),
        pytest.param(lambda e: e["estimate"].update(value=True), id="value_true"),
        pytest.param(lambda e: e["estimate"].update(value=None), id="value_null"),
        pytest.param(lambda e: e.update(estimate=None), id="estimate_and_unavailable_null"),
        pytest.param(lambda e: e.update(unavailable="too_few_runs"), id="estimate_with_unavailable"),
        pytest.param(lambda e: e.update(estimate="0.22"), id="estimate_not_an_object"),
        pytest.param(lambda e: e["estimate"].update(confidence="medium"), id="confidence_medium"),
        pytest.param(lambda e: e.pop("emerging"), id="emerging_absent"),
        pytest.param(lambda e: e.update(emerging=None), id="emerging_null"),
        pytest.param(lambda e: e.update(emerging="true"), id="emerging_a_string"),
        pytest.param(lambda e: e.update(not_filled=True), id="not_filled_true"),
        pytest.param(lambda e: e.update(not_filled=1.0), id="not_filled_a_float"),
        pytest.param(lambda e: e.update(not_filled=-1), id="not_filled_negative"),
        pytest.param(lambda e: e.update(not_filled="1"), id="not_filled_a_string"),
        pytest.param(lambda e: e.pop("not_filled"), id="not_filled_absent"),
        pytest.param(lambda e: e.update(runs_counted="4"), id="runs_counted_a_string"),
        pytest.param(lambda e: e.update(runs_counted=True), id="runs_counted_true"),
        pytest.param(lambda e: e.update(runs_counted=4.0), id="runs_counted_a_float"),
        pytest.param(lambda e: e.update(runs_counted=-1), id="runs_counted_negative"),
        pytest.param(lambda e: e["trend"].update(checks=[None, None]), id="two_checks"),
        pytest.param(lambda e: e["trend"].update(checks=[None, "-0.04", None]), id="check_a_string"),
        pytest.param(lambda e: e["trend"].update(checks=[None, True, None]), id="check_true"),
        pytest.param(lambda e: e["trend"].update(checks="n/a"), id="checks_not_a_list"),
        pytest.param(lambda e: e["trend"].pop("checks"), id="checks_missing"),
        pytest.param(lambda e: e["trend"].update(direction="worsening"), id="direction_unknown"),
        pytest.param(lambda e: e.update(trend=None), id="trend_null"),
        pytest.param(lambda e: e.update(estimate=None, unavailable=7), id="unavailable_not_a_string"),
        pytest.param(
            lambda e: e.update(estimate=None, unavailable="run_fill", not_filled=0), id="run_fill_with_none_not_filled"
        ),
        pytest.param(
            lambda e: e.update(estimate=None, unavailable="run_fill", not_filled=True), id="run_fill_count_true"
        ),
        pytest.param(
            lambda e: e.update(estimate=None, unavailable="too_few_runs", runs_counted="2"),
            id="too_few_runs_count_a_string",
        ),
        pytest.param(
            lambda e: (e.update(estimate=None, unavailable="too_few_runs"), e.pop("emerging")),
            id="unavailable_without_emerging",
        ),
    ],
)
def test_a_malformed_durability_entry_exits_1_without_a_traceback(install_mock_client, breaks) -> None:
    entry = _durability()
    breaks(entry)
    _refused(install_mock_client, _body(entry))
