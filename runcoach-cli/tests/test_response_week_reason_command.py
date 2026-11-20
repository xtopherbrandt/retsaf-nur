"""The note on an empty row of ``runcoach response`` (IDEA-232, the athlete's ruling of 2026-11-20
on the words), against a mocked API.

A week whose fixed value is unavailable carries ``reason`` ``{kind, runs}``; the row ends with its
note, two spaces after the last column:

- ``no_running``: ``no running``;
- ``no_strap_1hz``: ``N runs, none with a chest strap at 1 s``;
- ``not_saved``: ``N runs not saved; run runcoach response fill``;
- ``too_few_minutes``: ``too few minutes``.

One run is singular. A served row (``reason`` null) prints no note, and a body with no ``reason``
key (an API older than the note) prints the row as before. The expected lines are typed out here,
not built from the command's constants.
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
NOT_UNDERSTOOD = "the API's response could not be understood"
ZERO_COUNTS = {
    "computed": 0,
    "not_1hz": 0,
    "not_chest_strap": 0,
    "no_segments": 0,
    "not_saved": 0,
    "older_rules": 0,
}
EMPTY = "{week}         0                -      -     0"
SERVED = "{week}        11            145.0  1.350     2"


def _tied(unavailable: str | None) -> dict[str, Any]:
    return {
        "minutes": 0,
        "runs": 0,
        "threshold_from_s_km": None,
        "threshold_to_s_km": None,
        "threshold_confidence": None,
        "hr_bpm": None,
        "ef": None,
        "runs_by_threshold": {"tied": 0, "threshold_low": 0, "no_threshold": 0, "run_fill": 0},
        "unavailable": unavailable,
    }


_NO_KEY = object()


def _week(
    week_start: str,
    reason: Any = _NO_KEY,
    *,
    served: bool = False,
    tied: str | None = "no_runs",
    band_minutes: int = 0,
    runs: int = 0,
) -> dict[str, Any]:
    week: dict[str, Any] = {
        "week_start": week_start,
        "band_minutes": 11 if served else band_minutes,
        "runs": 2 if served else runs,
        "steady_minutes": 11 if served else band_minutes,
        "hr_at_reference_bpm": 145.0 if served else None,
        "ef": 1.35 if served else None,
        "unavailable": None if served else ("too_few_minutes" if band_minutes else "no_runs"),
    }
    if reason is not _NO_KEY:
        week["reason"] = reason
    if tied is not None:
        week["tied"] = _tied(tied)
    return week


def _body(weeks: list[dict], *, tied: bool = True) -> dict[str, Any]:
    body: dict[str, Any] = {
        "band": {"from_s_km": 285.0, "to_s_km": 315.0},
        "rules_version": 2,
        "weeks": weeks,
        "runs": [],
        "counts": dict(ZERO_COUNTS),
    }
    if tied:
        body["tied_band"] = {"from_fraction": 0.80, "to_fraction": 0.88}
        body["tied_unavailable"] = None
    return body


@pytest.fixture
def respond(install_mock_client) -> Callable[[dict[str, Any]], Any]:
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
    lines = result.output.splitlines()
    return lines[: lines.index("Runs with decoupling:") - 1]


def test_the_empty_rows_print_the_ruled_words(respond) -> None:
    body = _body(
        [
            _week("2023-08-07", {"kind": "no_running", "runs": 0}),
            _week("2023-08-14", {"kind": "no_strap_1hz", "runs": 4}),
            _week("2023-08-21", {"kind": "not_saved", "runs": 2}),
            _week(
                "2023-08-28",
                {"kind": "too_few_minutes", "runs": 1},
                tied="too_few_minutes",
                band_minutes=6,
                runs=1,
            ),
        ]
    )
    result = respond(body)
    assert result.exit_code == 0, result.output
    assert _table(result) == [
        WEEK_HEADER + "  " + TIED_HEADER,
        EMPTY.format(week="2023-08-07") + "  no running",
        EMPTY.format(week="2023-08-14") + "  4 runs, none with a chest strap at 1 s",
        EMPTY.format(week="2023-08-21") + "  2 runs not saved; run runcoach response fill",
        # The tied phrase in the tied columns, then the note: both, each in its own place.
        "2023-08-28         6                -      -     1  too few minutes  too few minutes",
    ]


def test_one_run_is_singular(respond) -> None:
    body = _body(
        [
            _week("2025-08-04", {"kind": "no_strap_1hz", "runs": 1}),
            _week("2025-08-11", {"kind": "not_saved", "runs": 1}),
            _week("2025-08-18", {"kind": "no_strap_1hz", "runs": 6}),
        ]
    )
    result = respond(body)
    assert result.exit_code == 0, result.output
    assert _table(result)[1:] == [
        EMPTY.format(week="2025-08-04") + "  1 run, none with a chest strap at 1 s",
        EMPTY.format(week="2025-08-11") + "  1 run not saved; run runcoach response fill",
        EMPTY.format(week="2025-08-18") + "  6 runs, none with a chest strap at 1 s",
    ]


def test_a_served_row_prints_no_note(respond) -> None:
    body = _body([_week("2026-11-02", None, served=True, tied="no_threshold")])
    result = respond(body)
    assert result.exit_code == 0, result.output
    assert _table(result)[1:] == [SERVED.format(week="2026-11-02") + "  no threshold"]


def test_an_api_without_the_reason_prints_the_row_as_before(respond) -> None:
    # A tied API with no reason key, and an API older than the tied band too.
    result = respond(_body([_week("2026-11-02"), _week("2026-11-09", served=True, tied="no_threshold")]))
    assert result.exit_code == 0, result.output
    assert _table(result)[1:] == [
        EMPTY.format(week="2026-11-02"),
        SERVED.format(week="2026-11-09") + "  no threshold",
    ]
    result = respond(_body([_week("2026-11-02", tied=None)], tied=False))
    assert result.exit_code == 0, result.output
    assert _table(result) == [
        WEEK_HEADER,
        EMPTY.format(week="2026-11-02"),
        "Tied band: not served by this API; update it and restart",
    ]


@pytest.mark.parametrize(
    "reason",
    [
        "no_running",
        {"kind": "rain", "runs": 0},
        {"kind": "no_running"},
        {"runs": 0},
        {"kind": "not_saved", "runs": "2"},
        {"kind": "not_saved", "runs": -1},
        {"kind": "not_saved", "runs": True},
    ],
)
def test_probe_a_malformed_reason_is_refused(respond, reason) -> None:
    """A reason the command cannot read is refused like any other malformed field, rather than
    printing a note the API did not mean."""
    result = respond(_body([_week("2026-11-02", reason)]))
    assert result.exit_code == 1
    assert NOT_UNDERSTOOD in result.output
