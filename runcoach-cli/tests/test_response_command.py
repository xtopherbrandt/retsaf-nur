"""Tests for ``runcoach response [--since DATE] [--until DATE]`` (F037 AC10's hint line and AC11,
against a mocked API; reference section 8).

The API is an ``httpx.MockTransport``. ``GET /metrics/response`` serves a ``ResponseMetrics`` body:
``band``, ``rules_version``, ``weeks`` (``week_start``, ``band_minutes``, ``runs``,
``steady_minutes``, ``hr_at_reference_bpm``, ``ef``, ``unavailable``), ``runs`` (``session_id``,
``local_date``, ``steady_minutes``, ``band_minutes``, ``decoupling_pct``,
``decoupling_unavailable``) and ``counts``, with F038's ``tied`` on each week, ``tied_band`` and
``tied_unavailable`` (``test_response_tied_command.py`` covers the tied columns). Every other
request is a 599 the command cannot mistake for an answer.

The expected lines are typed out here, so a change to the layout is a change to these tests.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest
from runcoach_cli import api_client
from runcoach_cli.main import app
from typer.testing import CliRunner

runner = CliRunner()

pytestmark = pytest.mark.usefixtures("prewritten_config")

PATH = "/metrics/response"
HEADER = (
    "Week of     Band min  HR at 4:45-5:15     EF  Runs"
    "  Tied band  Tied min  Tied HR  Tied EF         Threshold"
)
FILL_HINT = "Some runs have no current summary: run `runcoach response fill` to save them."
NO_ROUTE_LINE = (
    "the API at http://example.test has no response route (GET /metrics/response answered 404): "
    "update `runcoach-api` and restart it."
)

ZERO_COUNTS = {
    "computed": 0,
    "not_1hz": 0,
    "not_chest_strap": 0,
    "no_segments": 0,
    "not_saved": 0,
    "older_rules": 0,
}


def _week(
    week_start: str,
    band: int,
    runs: int,
    hr: float | None,
    ef: float | None,
    unavailable: str | None = None,
) -> dict[str, Any]:
    """A week whose tied value is unavailable: ``no_runs`` with no run, else ``no_threshold``."""
    return {
        "week_start": week_start,
        "band_minutes": band,
        "runs": runs,
        "steady_minutes": band,
        "hr_at_reference_bpm": hr,
        "ef": ef,
        "unavailable": unavailable,
        "tied": {
            "minutes": 0,
            "runs": 0,
            "threshold_from_s_km": None,
            "threshold_to_s_km": None,
            "threshold_confidence": None,
            "hr_bpm": None,
            "ef": None,
            "runs_by_threshold": {"tied": 0, "threshold_low": 0, "no_threshold": runs, "run_fill": 0},
            "unavailable": "no_runs" if runs == 0 else "no_threshold",
        },
    }


def _run(session_id: str, local_date: str, band: int, pct: float | None) -> dict[str, Any]:
    return {
        "session_id": session_id,
        "local_date": local_date,
        "steady_minutes": band + 4,
        "band_minutes": band,
        "decoupling_pct": pct,
        "decoupling_unavailable": None if pct is not None else "too_few_band_minutes",
    }


def _body(weeks: list[dict], runs: list[dict], **counts: int) -> dict[str, Any]:
    return {
        "band": {"from_s_km": 285.0, "to_s_km": 315.0},
        "rules_version": 1,
        "weeks": weeks,
        "runs": runs,
        "counts": {**ZERO_COUNTS, **counts},
        "tied_band": {"from_fraction": 0.80, "to_fraction": 0.88},
        "tied_unavailable": None,
    }


# The AC6 week: two computed runs of 6 and 5 band minutes, medians 145 bpm and 1.35.
AC6_BODY = _body(
    [_week("2026-11-02", 11, 2, 145.0, 1.35), _week("2026-11-09", 0, 0, None, None, "no_runs")],
    [_run("s-mon", "2026-11-02", 6, None), _run("s-sun", "2026-11-08", 5, None)],
    computed=2,
)


class _Api:
    """Records every request and answers it with ``handler(request)``."""

    def __init__(self, handler: Callable[[httpx.Request], httpx.Response]) -> None:
        self.handler = handler
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.handler(request)

    @property
    def listing_requests(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path == PATH]


def _listing(answer: Callable[[httpx.Request], httpx.Response]) -> Callable[[httpx.Request], httpx.Response]:
    """A handler answering ``GET /metrics/response`` with ``answer``; anything else is a 599."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == PATH:
            return answer(request)
        return httpx.Response(599, text=f"unexpected {request.method} {request.url.path}")

    return handler


@pytest.fixture
def serve(install_mock_client) -> Callable[..., _Api]:
    """``serve(body)`` answers the listing with ``body`` (200); ``serve(fn)`` answers it with
    ``fn(request)``; ``serve(handler=fn)`` answers every request with ``fn``."""

    def _serve(
        answer: Callable[[httpx.Request], httpx.Response] | dict[str, Any] | None = None,
        *,
        handler: Callable[[httpx.Request], httpx.Response] | None = None,
    ) -> _Api:
        if handler is None:
            assert answer is not None
            body = answer
            respond = (lambda _r: httpx.Response(200, json=body)) if isinstance(body, dict) else body
            handler = _listing(respond)
        api = _Api(handler)
        install_mock_client(api)
        return api

    return _serve


def test_ac11_the_week_line_the_runs_and_the_counts(serve) -> None:
    api = serve(AC6_BODY)

    result = runner.invoke(app, ["response", "--since", "2026-11-02"])

    assert result.exit_code == 0, result.output
    (request,) = api.listing_requests
    assert dict(request.url.params) == {"from": "2026-11-02"}
    assert result.output.splitlines() == [
        HEADER,
        "2026-11-02        11            145.0  1.350     2  no threshold",
        "2026-11-09         0                -      -     0",
        "",
        "Runs with decoupling:",
        "  none",
        "",
        "Computed 2, not 1 Hz 0, not chest strap 0, no segments 0, not saved 0, older rules 0",
    ]


def test_the_runs_with_a_decoupling_value_are_listed(serve) -> None:
    body = _body(
        [_week("2026-11-02", 66, 3, 146.2, 1.348)],
        [
            _run("s-a", "2026-11-02", 24, 5.0),
            _run("s-b", "2026-11-04", 12, None),
            _run("s-c", "2026-11-07", 30, -1.3),
        ],
        computed=3,
    )
    api = serve(body)

    result = runner.invoke(app, ["response", "--since", "2026-11-02", "--until", "2026-11-08"])

    assert result.exit_code == 0, result.output
    (request,) = api.listing_requests
    assert dict(request.url.params) == {"from": "2026-11-02", "to": "2026-11-08"}
    lines = result.output.splitlines()
    assert lines[1] == "2026-11-02        66            146.2  1.348     3  no threshold"
    at = lines.index("Runs with decoupling:")
    # The run with no decoupling value (12 band minutes) is not listed.
    assert lines[at + 1 : at + 4] == [
        "  2026-11-02   24 band min   5.0%",
        "  2026-11-07   30 band min  -1.3%",
        "",
    ]


def test_ac10_the_fill_hint_when_not_saved_or_older_rules(serve) -> None:
    weeks = [_week("2026-11-02", 0, 0, None, None, "no_runs")]
    for counts in (
        {"not_saved": 1},
        {"older_rules": 1},
        {"computed": 2, "not_1hz": 1, "not_saved": 1, "older_rules": 1},
    ):
        serve(_body(weeks, [], **counts))

        result = runner.invoke(app, ["response"])

        assert result.exit_code == 0, result.output
        lines = result.output.splitlines()
        print(counts, lines[-2:])
        assert lines[-1] == FILL_HINT
        full = {**ZERO_COUNTS, **counts}
        assert lines[-2] == (
            f"Computed {full['computed']}, not 1 Hz {full['not_1hz']}, not chest strap "
            f"{full['not_chest_strap']}, no segments {full['no_segments']}, not saved "
            f"{full['not_saved']}, older rules {full['older_rules']}"
        )


def test_no_fill_hint_when_every_row_is_current(serve) -> None:
    serve(
        _body(
            [_week("2026-11-02", 0, 0, None, None, "no_runs")],
            [],
            computed=4,
            not_1hz=2,
            not_chest_strap=1,
            no_segments=3,
        )
    )

    result = runner.invoke(app, ["response"])

    assert result.exit_code == 0, result.output
    assert "runcoach response fill" not in result.output
    assert result.output.splitlines()[-1] == (
        "Computed 4, not 1 Hz 2, not chest strap 1, no segments 3, not saved 0, older rules 0"
    )


def test_ac11_until_before_since_prints_the_422_detail_and_exits_1(serve) -> None:
    detail = [
        {
            "type": "value_error",
            "loc": ["query", "from"],
            "msg": "Value error, to (2026-11-01) is before from (2026-11-08)",
            "input": "2026-11-08",
        }
    ]
    api = serve(lambda _r: httpx.Response(422, json={"detail": detail}))

    result = runner.invoke(app, ["response", "--since", "2026-11-08", "--until", "2026-11-01"])

    assert result.exit_code == 1, result.output
    assert len(api.listing_requests) == 1
    assert (
        "API returned 422: query.from: Value error, to (2026-11-01) is before from (2026-11-08)"
        in result.output
    )
    assert "Runs with decoupling:" not in result.output


def test_ac11_an_api_without_the_route_says_to_update_runcoach_api(serve) -> None:
    serve(lambda _r: httpx.Response(404, json={"detail": "Not Found"}))

    result = runner.invoke(app, ["response"])

    assert result.exit_code == 1, result.output
    assert NO_ROUTE_LINE in result.output
    assert HEADER not in result.output


def test_an_unreachable_api_exits_1(serve) -> None:
    def refuse(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    serve(refuse)

    result = runner.invoke(app, ["response"])

    assert result.exit_code == 1, result.output
    assert "could not reach API at http://example.test" in result.output
    assert HEADER not in result.output


def test_a_malformed_body_exits_1(serve) -> None:
    serve({"weeks": [{"week_start": "2026-11-02"}], "runs": [], "counts": ZERO_COUNTS})

    result = runner.invoke(app, ["response"])

    assert result.exit_code == 1, result.output
    assert "the API's response could not be understood" in result.output


def test_the_listing_uses_the_list_timeout(serve, monkeypatch: pytest.MonkeyPatch) -> None:
    serve(AC6_BODY)
    timeouts: list[Any] = []
    real_get = httpx.Client.get

    def get(self: httpx.Client, url: str, **kwargs: Any) -> httpx.Response:
        timeouts.append(kwargs.get("timeout"))
        return real_get(self, url, **kwargs)

    monkeypatch.setattr(httpx.Client, "get", get)

    result = runner.invoke(app, ["response"])

    assert result.exit_code == 0, result.output
    assert timeouts == [api_client.LIST_TIMEOUT]


def _fill_api() -> Callable[[httpx.Request], httpx.Response]:
    """Serves one running session on ``GET /sessions`` and a computed row on its recompute; the
    listing route answers too, so a listing request would succeed and only the record shows it."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/sessions":
            item = {
                "session_id": "r1",
                "start_time": "2026-10-01T07:00:00+00:00",
                "sport": "running",
                "activity_tag": None,
                "name": None,
                "distance_m": 5000.0,
                "duration_s": 1500.0,
                "avg_pace_s_per_km": 300.0,
                "quality_flags": [],
                "workout_id": None,
            }
            return httpx.Response(200, json={"items": [item], "next_cursor": None})
        if request.method == "POST" and path == "/sessions/r1/response/recompute":
            row = {
                "session_id": "r1",
                "rules_version": 1,
                "status": "computed",
                "steady_minutes": 30,
                "band_minutes": 22,
                "decoupling_pct": 2.4,
                "decoupling_unavailable": None,
            }
            return httpx.Response(200, json=row)
        if request.method == "GET" and path == PATH:
            return httpx.Response(200, json=AC6_BODY)
        return httpx.Response(599, text=f"unexpected {request.method} {path}")

    return handler


def test_the_fill_subcommand_still_runs(serve) -> None:
    api = serve(handler=_fill_api())

    result = runner.invoke(app, ["response", "fill"])

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "Computed: 1",
        "Not 1 Hz: 0",
        "Not chest strap: 0",
        "No segments: 0",
        "Failed: 0",
    ]
    assert [(r.method, r.url.path) for r in api.requests] == [
        ("GET", "/sessions"),
        ("POST", "/sessions/r1/response/recompute"),
    ]


def test_fill_makes_no_listing_request(serve) -> None:
    api = serve(handler=_fill_api())

    result = runner.invoke(app, ["response", "fill"])

    assert result.exit_code == 0, result.output
    assert api.requests, "the fill made no request at all"
    assert api.listing_requests == []
    assert HEADER not in result.output


def test_an_option_before_fill_is_refused(serve) -> None:
    api = serve(AC6_BODY)

    result = runner.invoke(app, ["response", "--since", "2026-11-02", "fill"])

    assert result.exit_code == 2, result.output
    assert "--since" in result.output
    assert api.requests == []


def test_response_with_no_option_prints_the_listing_not_help(serve) -> None:
    api = serve(AC6_BODY)

    result = runner.invoke(app, ["response"])

    assert result.exit_code == 0, result.output
    (request,) = api.listing_requests
    assert dict(request.url.params) == {}
    assert "Usage:" not in result.output
    assert result.output.splitlines()[0] == HEADER
