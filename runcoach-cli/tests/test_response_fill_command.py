"""Tests for ``runcoach response fill`` (F037 AC9's CLI sentences, against a mocked API; reference
section 8).

The API is an ``httpx.MockTransport``: ``GET /sessions`` serves ``SessionPage`` bodies (``items`` of
``SessionSummary`` rows and an opaque ``next_cursor``), and ``POST /sessions/{id}/response/recompute``
serves a ``SessionResponseRow``: ``session_id``, ``rules_version``, ``status``, ``steady_minutes``,
``band_minutes``, ``decoupling_pct`` and ``decoupling_unavailable``.

A 404 has two readings: FastAPI's own ``{"detail": "Not Found"}`` (no such route: an API older than
the response summary) and the route's ``session <id> not found`` (the session went between the page
and the call). The first ends the command on the first call; the second is one listed failure.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest
from runcoach_cli import api_client
from runcoach_cli.commands import response
from runcoach_cli.main import app
from typer.testing import CliRunner

runner = CliRunner()

pytestmark = pytest.mark.usefixtures("prewritten_config")

PREFIX, SUFFIX = "/sessions/", "/response/recompute"


def _summary(session_id: str, sport: str = "running") -> dict[str, Any]:
    return {
        "session_id": session_id,
        "start_time": "2026-10-01T07:00:00+00:00",
        "sport": sport,
        "activity_tag": None,
        "name": None,
        "distance_m": 5000.0 if sport == "running" else None,
        "duration_s": 1500.0 if sport == "running" else None,
        "avg_pace_s_per_km": 300.0 if sport == "running" else None,
        "quality_flags": [],
        "workout_id": None,
    }


def _row(session_id: str, status: str = "computed") -> dict[str, Any]:
    computed = status == "computed"
    return {
        "session_id": session_id,
        "rules_version": 1,
        "status": status,
        "steady_minutes": 30 if computed else None,
        "band_minutes": 22 if computed else None,
        "decoupling_pct": 2.4 if computed else None,
        "decoupling_unavailable": None,
    }


def _ok(session_id: str) -> httpx.Response:
    return httpx.Response(200, json=_row(session_id))


class _Api:
    """Serves ``pages`` (item lists chained by cursors ``c1``, ``c2``...) and answers each response
    recompute with ``recompute(session_id)``; anything else is a 599 the command cannot mistake."""

    def __init__(self, pages: list[list[dict[str, Any]]], recompute: Callable[[str], httpx.Response]) -> None:
        self.pages = pages
        self.recompute = recompute
        self.list_requests: list[httpx.Request] = []
        self.recomputed: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/sessions":
            self.list_requests.append(request)
            since = request.url.params.get("since")
            index = 0 if since is None else int(since[1:])
            cursor = f"c{index + 1}" if index + 1 < len(self.pages) else None
            return httpx.Response(200, json={"items": self.pages[index], "next_cursor": cursor})
        if request.method == "POST" and path.startswith(PREFIX) and path.endswith(SUFFIX):
            session_id = path[len(PREFIX) : -len(SUFFIX)]
            self.recomputed.append(session_id)
            return self.recompute(session_id)
        return httpx.Response(599, text=f"unexpected {request.method} {path}")


@pytest.fixture
def serve(install_mock_client) -> Callable[..., _Api]:
    def _serve(pages: list[list[dict[str, Any]]], recompute: Callable[[str], httpx.Response]) -> _Api:
        api = _Api(pages, recompute)
        install_mock_client(api)
        return api

    return _serve


def test_ac9_the_fill_calls_the_route_for_each_running_session(
    serve, monkeypatch: pytest.MonkeyPatch
) -> None:
    pages = [
        [_summary("r1"), _summary("w1", sport="cycling"), _summary("r2")],
        [_summary("r3"), _summary("w2", sport="other")],
        [_summary("r4")],
    ]
    api = serve(pages, _ok)
    timeouts: list[Any] = []
    real_post = httpx.Client.post

    def post(self: httpx.Client, url: str, **kwargs: Any) -> httpx.Response:
        timeouts.append(kwargs.get("timeout"))
        return real_post(self, url, **kwargs)

    monkeypatch.setattr(httpx.Client, "post", post)

    result = runner.invoke(app, ["response", "fill"])

    assert result.exit_code == 0, result.output
    assert [r.url.params.get("since") for r in api.list_requests] == [None, "c1", "c2"]
    assert {r.url.params.get("limit") for r in api.list_requests} == {"200"}
    assert api.recomputed == ["r1", "r2", "r3", "r4"]
    assert timeouts == [api_client.RECOMPUTE_TIMEOUT] * 4
    assert "Computed: 4" in result.output.splitlines()


def test_ac9_prints_computed_and_one_line_per_other_status(serve) -> None:
    statuses = {
        "a": "computed",
        "b": "not_1hz",
        "c": "computed",
        "d": "not_1hz",
        "e": "not_1hz",
        "f": "no_segments",
        "g": "computed",
    }

    def answer(session_id: str) -> httpx.Response:
        return httpx.Response(200, json=_row(session_id, statuses[session_id]))

    serve([[_summary(s) for s in statuses]], answer)

    result = runner.invoke(app, ["response", "fill"])

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "Computed: 3",
        "Not 1 Hz: 3",
        "Not chest strap: 0",
        "No segments: 1",
        "Failed: 0",
    ]


def test_ac9_a_failed_recompute_is_listed_and_exits_1_after_the_walk(serve) -> None:
    def answer(session_id: str) -> httpx.Response:
        if session_id == "r2":
            return httpx.Response(
                500, json={"detail": "session r2: the response summary could not be recomputed"}
            )
        if session_id == "r3":
            return httpx.Response(200, json={"session_id": "r3", "status": "sideways"})
        if session_id == "r4":
            return httpx.Response(422, json={"detail": "session r4 is not a run (sport: cycling)"})
        return _ok(session_id)

    api = serve([[_summary(s) for s in ("r1", "r2", "r3", "r4", "r5")]], answer)

    result = runner.invoke(app, ["response", "fill"])

    assert result.exit_code == 1, result.output
    assert api.recomputed == ["r1", "r2", "r3", "r4", "r5"]
    lines = result.output.splitlines()
    assert "Computed: 2" in lines
    failed_at = lines.index("Failed: 3")
    assert (
        lines[failed_at + 1]
        == "  r2: API returned 500: session r2: the response summary could not be recomputed"
    )
    assert lines[failed_at + 2].startswith("  r3: the API's response could not be understood")
    assert lines[failed_at + 3] == "  r4: API returned 422: session r4 is not a run (sport: cycling)"
    assert "3 of 5 sessions failed" in result.output


@pytest.mark.parametrize("status", [[], {}, 7, None], ids=["list", "object", "number", "null"])
def test_a_status_that_is_not_a_string_is_a_listed_failure_and_the_walk_goes_on(serve, status) -> None:
    def answer(session_id: str) -> httpx.Response:
        if session_id == "odd":
            return httpx.Response(200, json={**_row("odd"), "status": status})
        return _ok(session_id)

    api = serve([[_summary("r1"), _summary("odd"), _summary("r3")]], answer)

    result = runner.invoke(app, ["response", "fill"])

    print(result.output)
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.exit_code == 1, result.output
    assert api.recomputed == ["r1", "odd", "r3"]
    lines = result.output.splitlines()
    assert "Computed: 2" in lines
    failed_at = lines.index("Failed: 1")
    assert lines[failed_at + 1] == (
        "  odd: the API's response could not be understood: not a response row of a known status "
        f"({status!r})"
    )


def test_an_unreachable_api_exits_1_at_once(serve, install_mock_client) -> None:
    def answer(session_id: str) -> httpx.Response:
        if session_id == "r2":
            raise httpx.ConnectError("refused")
        return _ok(session_id)

    api = serve([[_summary("r1"), _summary("r2"), _summary("r3")]], answer)

    result = runner.invoke(app, ["response", "fill"])

    assert result.exit_code == 1, result.output
    assert api.recomputed == ["r1", "r2"]
    assert "could not reach API at http://example.test" in result.output
    assert "Computed:" not in result.output

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    install_mock_client(refuse)

    result = runner.invoke(app, ["response", "fill"])

    assert result.exit_code == 1, result.output
    assert "could not reach API at http://example.test" in result.output
    assert "Computed:" not in result.output


def test_a_route_404_says_to_update_runcoach_api(serve) -> None:
    api = serve(
        [[_summary("r1"), _summary("r2")]],
        lambda session_id: httpx.Response(404, json={"detail": "Not Found"}),
    )

    result = runner.invoke(app, ["response", "fill"])

    assert result.exit_code == 1, result.output
    assert api.recomputed == ["r1"]
    assert "has no response route" in result.output
    assert "update `runcoach-api`" in result.output
    assert "Computed:" not in result.output


def test_a_session_404_is_a_listed_failure(serve) -> None:
    def answer(session_id: str) -> httpx.Response:
        if session_id == "gone":
            return httpx.Response(404, json={"detail": "session gone not found"})
        return _ok(session_id)

    api = serve([[_summary("gone"), _summary("r2")]], answer)

    result = runner.invoke(app, ["response", "fill"])

    assert result.exit_code == 1, result.output
    assert api.recomputed == ["gone", "r2"]
    lines = result.output.splitlines()
    assert "Computed: 1" in lines
    assert "Failed: 1" in lines
    assert "  gone: API returned 404: session gone not found" in lines
    assert "has no response route" not in result.output


def test_a_later_not_found_404_is_a_listed_failure(serve) -> None:
    def answer(session_id: str) -> httpx.Response:
        if session_id == "r2":
            return httpx.Response(404, json={"detail": "Not Found"})
        return _ok(session_id)

    api = serve([[_summary("r1"), _summary("r2"), _summary("r3")]], answer)

    result = runner.invoke(app, ["response", "fill"])

    assert result.exit_code == 1, result.output
    assert api.recomputed == ["r1", "r2", "r3"]
    assert "  r2: API returned 404: Not Found" in result.output.splitlines()


def test_progress_every_100(serve) -> None:
    pages = [[_summary(f"a{i:03d}") for i in range(200)], [_summary(f"b{i:03d}") for i in range(50)]]
    serve(pages, _ok)

    result = runner.invoke(app, ["response", "fill"])

    assert result.exit_code == 0, result.output
    progress = [line for line in result.output.splitlines() if line.startswith("Progress:")]
    assert progress == ["Progress: 100 of 250", "Progress: 200 of 250"]
    assert "Computed: 250" in result.output.splitlines()
    assert response.PROGRESS_STEP == 100


def test_the_response_group_help_lists_fill() -> None:
    # Bare ``runcoach response`` prints the weekly listing (test_response_command.py); the group's
    # help still names the subcommand.
    result = runner.invoke(app, ["response", "--help"])

    assert result.exit_code == 0, result.output
    assert "fill" in result.output
