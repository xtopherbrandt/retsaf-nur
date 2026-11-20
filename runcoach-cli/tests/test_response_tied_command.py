"""Tests for the tied columns of ``runcoach response`` (F038 AC10, AC7's command half and AC13's
command half, against a mocked API; F038 reference section 5).

The API is an ``httpx.MockTransport`` serving hand-built ``GET /metrics/response`` bodies, one week
per tied state where a test needs several. The command prints one table: F037's fixed columns
(``WEEK_HEADER``), then the tied ones (``TIED_HEADER``): the band as paces, from the smallest
threshold over 0.88 to the largest over 0.80; the tied minutes, HR (0.1) and EF (0.001); the
threshold with the week's ``threshold_confidence``; and ``(N not filled)`` after a served value whose
week has ``runs_by_threshold.run_fill`` N above zero. A week whose tied value is unavailable prints
one phrase in the tied columns, or nothing for ``no_runs``.

The expected lines are typed out here, not built from the command's constants, so a change to the
layout is a change to these tests. Worked edges (F038 reference section 3): ``T`` 264.09 gives the
band 5:00-5:30 and the threshold 4:24; ``T`` 243 and 264.09 in one week give the band 4:36-5:30 and
the threshold 4:03-4:24.

The adversarial probes (the degenerate forms of every tied field the line reads) are the
``test_probe_...`` tests at the end; each one's docstring says why its outcome is the intended one.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest
from runcoach_cli.main import app
from typer.testing import CliRunner

runner = CliRunner()

pytestmark = pytest.mark.usefixtures("prewritten_config")

PATH = "/metrics/response"
WEEK_HEADER = "Week of     Band min  HR at 4:45-5:15     EF  Runs"
TIED_HEADER = "Tied band  Tied min  Tied HR  Tied EF         Threshold"
HEADER = WEEK_HEADER + "  " + TIED_HEADER
NOT_SERVED_LINE = "Tied band: not served by this API; update it and restart"
NOT_UNDERSTOOD = "the API's response could not be understood"

ZERO_COUNTS = {
    "computed": 0,
    "not_1hz": 0,
    "not_chest_strap": 0,
    "no_segments": 0,
    "not_saved": 0,
    "older_rules": 0,
}

# The fixed columns of a week with 11 band minutes over 2 runs, and of a week with no run.
FIXED = "{week}        11            145.0  1.350     2"
FIXED_EMPTY = "{week}         0                -      -     0"
# The tied columns of a week served at T 264.09 (high), 40 tied minutes, 150.4 bpm, 1.302.
SERVED = "  5:00-5:30        40    150.4    1.302         4:24 high"


def _tied(
    unavailable: str | None = None,
    *,
    lo: float | None = None,
    hi: float | None = None,
    confidence: str | None = None,
    minutes: int = 0,
    runs: int = 0,
    hr: float | None = None,
    ef: float | None = None,
    run_fill: Any = 0,
) -> dict[str, Any]:
    return {
        "minutes": minutes,
        "runs": runs,
        "threshold_from_s_km": lo,
        "threshold_to_s_km": hi,
        "threshold_confidence": confidence,
        "hr_bpm": hr,
        "ef": ef,
        "runs_by_threshold": {"tied": runs, "threshold_low": 0, "no_threshold": 0, "run_fill": run_fill},
        "unavailable": unavailable,
    }


def _served(t: float = 264.09, confidence: str = "high", **overrides: Any) -> dict[str, Any]:
    """A served tied value: 40 tied minutes over 2 runs at threshold ``t``, 150.4 bpm, 1.302."""
    fields: dict[str, Any] = {
        "lo": t,
        "hi": t,
        "confidence": confidence,
        "minutes": 40,
        "runs": 2,
        "hr": 150.4,
        "ef": 1.302,
    }
    fields.update(overrides)
    return _tied(**fields)


def _week(week_start: str, tied: dict[str, Any] | None, *, empty: bool = False) -> dict[str, Any]:
    """A week with the fixed values ``FIXED`` prints (``FIXED_EMPTY`` when ``empty``); ``tied`` None
    leaves the key out, as an API older than the tied band does."""
    week: dict[str, Any] = {
        "week_start": week_start,
        "band_minutes": 0 if empty else 11,
        "runs": 0 if empty else 2,
        "steady_minutes": 0 if empty else 11,
        "hr_at_reference_bpm": None if empty else 145.0,
        "ef": None if empty else 1.35,
        "unavailable": "no_runs" if empty else None,
    }
    if tied is not None:
        week["tied"] = tied
    return week


def _body(weeks: list[dict], *, tied_unavailable: str | None = None, older: bool = False) -> dict[str, Any]:
    body: dict[str, Any] = {
        "band": {"from_s_km": 285.0, "to_s_km": 315.0},
        "rules_version": 2,
        "weeks": weeks,
        "runs": [],
        "counts": {**ZERO_COUNTS, "computed": 2},
    }
    if not older:
        body["tied_band"] = {"from_fraction": 0.80, "to_fraction": 0.88}
        body["tied_unavailable"] = tied_unavailable
    return body


@pytest.fixture
def respond(install_mock_client) -> Callable[[dict[str, Any]], Any]:
    """``respond(body)`` serves ``body`` on the listing and runs ``runcoach response``."""

    def _respond(body: dict[str, Any]):
        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET" and request.url.path == PATH:
                return httpx.Response(200, json=body)
            return httpx.Response(599, text=f"unexpected {request.method} {request.url.path}")

        install_mock_client(handler)
        result = runner.invoke(app, ["response"])
        print(result.output)
        return result

    return _respond


def _table(result) -> list[str]:
    """The printed lines down to the blank line before ``Runs with decoupling:``."""
    lines = result.output.splitlines()
    return lines[: lines.index("Runs with decoupling:") - 1]


def test_ac10_each_tied_state_prints_its_row(respond) -> None:
    body = _body(
        [
            _week("2026-09-07", _served()),
            _week("2026-09-14", _tied("no_threshold")),
            _week("2026-09-21", _tied("threshold_low")),
            _week("2026-09-28", _tied("run_fill")),
            _week(
                "2026-10-05",
                _tied("too_few_minutes", lo=264.09, hi=264.09, confidence="high", minutes=6, runs=1),
            ),
            _week("2026-10-12", _tied("no_runs"), empty=True),
            _week("2026-10-19", _tied("threshold_unreadable")),
        ]
    )

    result = respond(body)

    assert result.exit_code == 0, result.output
    assert _table(result) == [
        HEADER,
        "2026-09-07        11            145.0  1.350     2" + SERVED,
        "2026-09-14        11            145.0  1.350     2  no threshold",
        "2026-09-21        11            145.0  1.350     2  threshold low",
        "2026-09-28        11            145.0  1.350     2  run fill",
        "2026-10-05        11            145.0  1.350     2  too few minutes",
        "2026-10-12         0                -      -     0",
        "2026-10-19        11            145.0  1.350     2  threshold unreadable",
    ]


def test_ac10_the_threshold_prints_with_the_weeks_lowest_confidence(respond) -> None:
    """The week's ``threshold_confidence`` is the one printed; a run's own ``high`` is not read."""
    body = _body([_week("2026-11-02", _served(confidence="medium"))])
    body["runs"] = [
        {
            "session_id": "s-high",
            "local_date": "2026-11-03",
            "steady_minutes": 30,
            "band_minutes": 11,
            "decoupling_pct": None,
            "decoupling_unavailable": "too_few_band_minutes",
            "threshold_s_km": 264.09,
            "threshold_confidence": "high",
            "tied_minutes": 30,
        }
    ]

    result = respond(body)

    assert result.exit_code == 0, result.output
    assert _table(result)[1] == (
        "2026-11-02        11            145.0  1.350     2  5:00-5:30        40    150.4    1.302       4:24 medium"
    )
    assert " high" not in result.output


def test_ac10_two_thresholds_print_a_range_and_the_band_from_the_smallest_lower_to_the_largest_upper_edge(
    respond,
) -> None:
    """T 243 and 264.09: the band from 243 / 0.88 (276.14, 4:36) to 264.09 / 0.80 (330.11, 5:30)."""
    body = _body([_week("2026-11-02", _served(lo=243.0, hi=264.09))])

    result = respond(body)

    assert result.exit_code == 0, result.output
    assert _table(result)[1] == (
        "2026-11-02        11            145.0  1.350     2  4:36-5:30        40    150.4    1.302    4:03-4:24 high"
    )


def test_ac7_a_served_tied_value_with_run_fill_prints_n_not_filled(respond) -> None:
    """F038 AC7's second week: 12 tied minutes beside one rules-version-1 run (ruling R7)."""
    body = _body(
        [
            _week("2026-11-02", _tied("run_fill", run_fill=1)),
            _week("2026-11-09", _served(minutes=12, runs=1, run_fill=1)),
        ]
    )

    result = respond(body)

    assert result.exit_code == 0, result.output
    assert _table(result)[1:] == [
        "2026-11-02        11            145.0  1.350     2  run fill",
        (
            "2026-11-09        11            145.0  1.350     2  5:00-5:30        12    150.4    1.302         4:24 high"
            "  (1 not filled)"
        ),
    ]


def test_ac13_threshold_unreadable_prints_the_phrase_and_the_message_once(respond) -> None:
    message = "naive start_time 2026-10-04T08:00:00 on a threshold effort"
    weeks = ["2026-11-02", "2026-11-09", "2026-11-16"]
    faulted = _body([_week(w, _tied("threshold_unreadable")) for w in weeks], tied_unavailable=message)
    clean = _body([_week(w, _tied("no_threshold")) for w in weeks])

    result = respond(faulted)
    fixed = [line[:50] for line in _table(respond(clean))]

    assert result.exit_code == 0, result.output
    assert result.output.count("threshold unreadable") == 3
    assert result.output.count(message) == 1
    # The table, then the message on its own line under it, then the blank before the runs.
    table, message_line = _table(result)[:-1], _table(result)[-1]
    assert message_line == f"Threshold could not be read: {message}"
    assert [line[:50] for line in table] == fixed
    assert table[1:] == [f"{w}        11            145.0  1.350     2  threshold unreadable" for w in weeks]


def test_the_printed_header_is_the_fixed_header_then_the_tied_header(respond) -> None:
    from runcoach_cli.commands.response import TIED_HEADER as PRINTED_TIED
    from runcoach_cli.commands.response import WEEK_HEADER as PRINTED_WEEK

    result = respond(_body([_week("2026-11-02", _served())]))

    assert result.exit_code == 0, result.output
    assert PRINTED_WEEK == WEEK_HEADER
    assert PRINTED_TIED == TIED_HEADER
    assert result.output.splitlines()[0] == PRINTED_WEEK + "  " + PRINTED_TIED


@pytest.mark.parametrize("older", ["no tied on the weeks", "no tied_band"])
def test_an_api_without_the_tied_fields_prints_the_fixed_columns_and_one_not_served_line(
    respond, older: str
) -> None:
    if older == "no tied on the weeks":
        body = _body([_week("2026-11-02", None), _week("2026-11-09", None, empty=True)])
        del body["tied_unavailable"]
    else:
        body = _body(
            [_week("2026-11-02", _served()), _week("2026-11-09", _tied("no_runs"), empty=True)], older=True
        )

    result = respond(body)

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[:5] == [
        WEEK_HEADER,
        "2026-11-02        11            145.0  1.350     2",
        "2026-11-09         0                -      -     0",
        NOT_SERVED_LINE,
        "",
    ]
    assert lines[5] == "Runs with decoupling:"
    assert result.output.count(NOT_SERVED_LINE) == 1


@pytest.mark.parametrize(
    "where, tied",
    [
        ("a string threshold", _served(lo="264.09")),
        ("a string minutes", _served(minutes="40")),
        ("a string tied HR", _served(hr="150.4")),
        ("a confidence outside low/medium/high", _served(confidence="certain")),
        ("an unknown phrase", _tied("threshold_missing")),
        ("tied not an object", "no_threshold"),
        ("runs_by_threshold not an object", {**_served(), "runs_by_threshold": [0, 0, 0, 1]}),
    ],
)
def test_a_malformed_tied_field_exits_1_without_a_traceback(respond, where: str, tied: Any) -> None:
    result = respond(_body([_week("2026-11-02", tied)]))

    assert result.exit_code == 1, (where, result.output)
    assert NOT_UNDERSTOOD in result.output
    assert "Traceback" not in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)


def test_a_malformed_tied_unavailable_or_tied_band_exits_1(respond) -> None:
    for body in (
        _body([_week("2026-11-02", _served())], tied_unavailable=42),  # type: ignore[arg-type]
        {**_body([_week("2026-11-02", _served())]), "tied_band": None},
        # tied on one week and not on the other: neither an older API nor this one.
        _body([_week("2026-11-02", _served()), _week("2026-11-09", None)]),
    ):
        result = respond(body)

        assert result.exit_code == 1, result.output
        assert NOT_UNDERSTOOD in result.output


# The adversarial probes: each degenerate form of a field the line reads, and why its outcome is
# the intended one.


def _row(respond, tied: Any, **body_fields: Any):
    body = _body([_week("2026-11-02", tied)], **body_fields)
    result = respond(body)
    return result, (_table(result)[1] if result.exit_code == 0 else None)


def test_probe_equal_ends_print_one_pace(respond) -> None:
    """from == to is one threshold: one pace, as the line's own rule for ends printing the same."""
    _, row = _row(respond, _served(lo=264.09, hi=264.09))
    assert row is not None and row.endswith("  5:00-5:30        40    150.4    1.302         4:24 high")


def test_probe_ends_that_print_the_same_pace_print_one(respond) -> None:
    """264.2 and 264.4 both print 4:24: one pace, not ``4:24-4:24``; the band still spans both."""
    _, row = _row(respond, _served(lo=264.2, hi=264.4))
    assert row is not None and row.endswith("4:24 high")
    assert "4:24-4:24" not in row


def test_probe_the_log_speed_round_trip_prints_the_round_pace(respond) -> None:
    """299.99999999999994 is 300 to the reader: 5:00, and the band 5:41-6:15 (340.9 and 375.0)."""
    _, row = _row(respond, _served(lo=299.99999999999994, hi=299.99999999999994))
    assert row is not None and row.endswith("  5:41-6:15        40    150.4    1.302         5:00 high")


@pytest.mark.parametrize(
    "why, tied",
    [
        ("from > to: the API says from is the smallest", _served(lo=264.09, hi=243.0)),
        ("a null threshold beside a served HR", _served(lo=None, hi=None)),
        ("a null confidence on a served week", _served(confidence=None)),
        ("a negative threshold", _served(lo=-264.09, hi=264.09)),
        ("a bool run_fill", _served(run_fill=True)),
        ("a negative run_fill", _served(run_fill=-1)),
    ],
)
def test_probe_an_inconsistent_served_week_exits_1(respond, why: str, tied: Any) -> None:
    """A served week must carry an ordered, positive threshold range and a confidence: without them
    the band and threshold columns would print a value the API did not mean, so the body is refused
    as not understood, like any other malformed field."""
    result, _ = _row(respond, tied)
    assert result.exit_code == 1, (why, result.output)
    assert NOT_UNDERSTOOD in result.output


def test_probe_a_low_confidence_on_a_served_week_prints_low(respond) -> None:
    """The route never serves ``low`` on a served week, but the word is one the command knows: it
    prints what the API said rather than refusing a value it can display truthfully."""
    _, row = _row(respond, _served(confidence="low"))
    assert row is not None and row.endswith("4:24 low")


def test_probe_a_served_value_beside_an_unavailable_reason_prints_the_phrase(respond) -> None:
    """``unavailable`` set means the value is not served, whatever else the week carries: the
    phrase prints and the stray HR, EF and threshold do not."""
    _, row = _row(respond, _served(unavailable="too_few_minutes"))
    assert row == "2026-11-02        11            145.0  1.350     2  too few minutes"


@pytest.mark.parametrize("run_fill, suffix", [(0, ""), (1, "  (1 not filled)"), (3, "  (3 not filled)")])
def test_probe_run_fill_counts(respond, run_fill: int, suffix: str) -> None:
    _, row = _row(respond, _served(run_fill=run_fill))
    assert row == "2026-11-02        11            145.0  1.350     2" + SERVED + suffix


def test_probe_run_fill_on_an_unavailable_week_is_not_printed(respond) -> None:
    """``(N not filled)`` qualifies a served value; an unavailable week's phrase says it already."""
    _, row = _row(respond, _tied("too_few_minutes", run_fill=2))
    assert row == "2026-11-02        11            145.0  1.350     2  too few minutes"


def test_probe_every_week_unreadable_with_no_message_prints_no_message_line(respond) -> None:
    result = respond(_body([_week("2026-11-02", _tied("threshold_unreadable"))]))
    assert result.exit_code == 0, result.output
    assert "Threshold could not be read" not in result.output
    assert _table(result)[-1].endswith("  threshold unreadable")


def test_probe_a_message_with_a_newline_or_control_characters_prints_on_one_line(respond) -> None:
    """As ``runcoach state`` prints a served reason: each control character becomes ``?``."""
    message = "bad start_time\n2026-10-04\x1b[31m"
    result = respond(_body([_week("2026-11-02", _tied("threshold_unreadable"))], tied_unavailable=message))
    assert result.exit_code == 0, result.output
    assert "Threshold could not be read: bad start_time?2026-10-04?[31m" in result.output.splitlines()
    assert "\x1b" not in result.output


def test_probe_other_tied_band_fractions_do_not_move_the_printed_band(respond) -> None:
    """The printed band comes from the thresholds at 0.88 and 0.80; ``tied_band`` is not read."""
    body = _body([_week("2026-11-02", _served())])
    body["tied_band"] = {"from_fraction": 0.70, "to_fraction": 0.95}
    result = respond(body)
    assert result.exit_code == 0, result.output
    assert _table(result)[1].endswith(SERVED)
