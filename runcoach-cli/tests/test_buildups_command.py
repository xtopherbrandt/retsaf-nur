"""Tests for ``runcoach buildups`` (F041 AC10, CLI half; reference section 8), against a mocked API.

The API is an ``httpx.MockTransport`` serving bodies shaped as the served ``GET /metrics/buildups``:
200 with ``{"buildups": [...], "history_provisional", "episodes_recorded", "resting_hr_rows"}``;
422 with FastAPI's ``detail`` list naming the refused parameter and dates; 404 as an API without
the route answers; and the bare 500 a store error gives.

Every value served here is made up (dates in 2031-2032, figures chosen to show the rounding).

**The layout these tests pin.** Once at the top, the running-only line, then ``no episodes
recorded`` and ``no resting HR rows`` when the counts are 0. Then one block per build-up, oldest
first, a blank line before each:

    Build-up 2031-01-05 to peak 2031-02-24: 7.1 weeks
      CTL 30.0 -> 45.3
      steepest week: +6.2
      runs without load: 2
      cost of work at 4:45-5:15/km: HR 146.1 -> 144.7, EF 1.387 -> 1.391 (8 weeks with a value, 4 at each end)
        first: weeks of 2031-01-05..2031-01-26
        last: weeks of 2031-02-02..2031-02-23
      resting HR: 48.0 -> 46.5
      races:
        2031-02-20  City Half  21.10 km  1:35:12  avg HR 160  effort real
      cut at episode 3
      rebuild end not recorded
      during: none
      ended by: episode 4 (2031-03-01, load injury, calf achilles)

An ongoing build-up's header ends ``ongoing through <today>`` and its CTL line gives today's CTL; its
last cost-of-work weeks read ``last, to the peak <peak>: weeks of ...`` and its resting HR line ends
``, last to the peak <peak>``, since both end windows stop at the CTL peak, not today. An empty
``ended_by`` prints ``no episode``, or ``ongoing`` for an ongoing build-up.

**Adversarial probe table** (rule adversarial-input-probes-are-a-task-deliverable):

| input served, options | result | test |
|---|---|---|
| two build-ups served newest first | blocks oldest first, the top line once | ``test_one_block_per_build_up_oldest_first`` |
| weeks 50/7 unrounded; CTL, HR and EF with more digits | 7.1, one decimal, 0.1, 0.001 | ``test_one_block_per_build_up_oldest_first`` |
| one, two and no build-ups | the running-only line exactly once | ``test_the_running_only_line_is_printed_once`` |
| episodes_recorded 0, resting_hr_rows 0, each alone and both | the line for each 0, none for a count | ``test_no_episodes_and_no_resting_hr_lines`` |
| an ongoing build-up with empty ``ended_by`` | ``ongoing through`` today, today's CTL, ``ended by: ongoing`` | ``test_an_ongoing_build_up_prints_through_today`` |
| an ongoing build-up's end windows | the last weeks and resting window say they end at the peak | ``test_an_ongoing_build_ups_last_windows_say_they_end_at_the_peak`` |
| each cost-of-work reason; a too-few-days and a no-rows resting HR; steepest week null | the reason in words with the count | ``test_unavailable_cost_of_work_prints_its_reason`` |
| ``--since``/``--until`` alone, both, as typed | sent as ``from``/``to`` unchanged | ``test_since_and_until_are_passed`` |
| 422 | the API's detail, exit 1, no block | ``test_a_422_prints_the_api_detail`` |
| 404, 500, unreachable | update line / status and body / the shared line, exit 1 | ``test_other_failures_exit_non_zero`` |
| an empty list, with and without ``history_provisional`` | ``No build-ups in this range`` and the provisional line | ``test_an_empty_list_says_so`` |
| a body that is not the shape | not understood, exit 1, no block | ``test_a_malformed_body_is_reported_not_raised`` |
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest
import typer
from runcoach_cli import api_client
from runcoach_cli.commands import buildups
from runcoach_cli.main import app
from typer.testing import CliRunner

runner = CliRunner()

pytestmark = pytest.mark.usefixtures("prewritten_config")

URL = "http://example.test/metrics/buildups"
RUNNING_ONLY = "Load counts running only: rides, swims and other sports are not in these numbers"
NO_ROUTE = "the API does not serve build-ups: update it and restart the API"


def _value(hr: float, ef: float, weeks: int, first: str, last: str) -> dict[str, Any]:
    return {"hr_bpm": hr, "ef": ef, "weeks": weeks, "first_monday": first, "last_monday": last}


def _cost(n: int = 8, unavailable: str | None = None) -> dict[str, Any]:
    if unavailable is not None:
        return {"first": None, "last": None, "weeks_with_value": n, "unavailable": unavailable}
    return {
        "first": _value(146.06, 1.3871, 4, "2031-01-05", "2031-01-26"),
        "last": _value(144.7, 1.391, 4, "2031-02-02", "2031-02-23"),
        "weeks_with_value": n,
        "unavailable": None,
    }


def _rhr(bpm: float | None, days: int, unavailable: str | None = None) -> dict[str, Any]:
    return {"bpm": bpm, "days": days, "unavailable": unavailable}


def _episode(episode_id: int, first_day: str, cause: str = "load_injury", site: str | None = "calf_achilles"):
    return {"episode_id": episode_id, "first_day": first_day, "cause": cause, "body_site": site}


def _buildup(start: str = "2031-01-05", peak: str = "2031-02-24", weeks: float = 50 / 7, **changes: Any):
    row: dict[str, Any] = {
        "start": start,
        "peak": peak,
        "ongoing": False,
        "through": None,
        "ctl_start": 29.96,
        "ctl_peak": 45.26,
        "ctl_today": None,
        "weeks": weeks,
        "steepest_week": 6.249,
        "runs_without_load": 2,
        "cost_of_work": _cost(),
        "resting_hr": {"first": _rhr(48.0, 14), "last": _rhr(46.5, 12)},
        "races": [],
        "cut_by": None,
        "rebuild_end_not_recorded": False,
        "during": [],
        "ended_by": [],
    }
    row.update(changes)
    return row


def _body(rows: list[dict[str, Any]], episodes: int = 5, rhr_rows: int = 100, provisional: bool = False):
    return {
        "buildups": rows,
        "history_provisional": provisional,
        "episodes_recorded": episodes,
        "resting_hr_rows": rhr_rows,
    }


class _Recorder:
    def __init__(self, respond: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[httpx.Request] = []
        self._respond = respond

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._respond(request)


@pytest.fixture
def serve(install_mock_client) -> Callable[..., _Recorder]:
    def _serve(body: Any = None, respond=None) -> _Recorder:
        recorder = _Recorder(respond or (lambda request: httpx.Response(200, json=body)))
        install_mock_client(recorder)
        return recorder

    return _serve


def _lines(*args: str) -> list[str]:
    result = runner.invoke(app, ["buildups", *args])
    assert result.exit_code == 0, result.output
    return result.output.splitlines()


FIRST_BLOCK = [
    "Build-up 2031-01-05 to peak 2031-02-24: 7.1 weeks",
    "  CTL 30.0 -> 45.3",
    "  steepest week: +6.2",
    "  runs without load: 2",
    "  cost of work at 4:45-5:15/km: HR 146.1 -> 144.7, EF 1.387 -> 1.391 (8 weeks with a value, 4 at each end)",
    "    first: weeks of 2031-01-05..2031-01-26",
    "    last: weeks of 2031-02-02..2031-02-23",
    "  resting HR: 48.0 -> 46.5",
    "  races:",
    "    2031-02-20  City Half  21.10 km  1:35:12  avg HR 160  effort real",
    "    2031-02-23  -  -  -  -  effort unknown",
    "  cut at episode 3",
    "  rebuild end not recorded",
    "  during: episode 7 (2031-02-01, illness)",
    "  ended by: episode 4 (2031-03-01, load injury, calf achilles), episode 5 (2031-03-02, accident, knee)",
]


def _first() -> dict[str, Any]:
    return _buildup(
        races=[
            {
                "date": "2031-02-20",
                "name": "City Half",
                "distance_m": 21097.5,
                "duration_s": 5712.4,
                "avg_heart_rate": 159.6,
                "effort": "real",
            },
            {
                "date": "2031-02-23",
                "name": None,
                "distance_m": None,
                "duration_s": None,
                "avg_heart_rate": None,
                "effort": "unknown",
            },
        ],
        cut_by=3,
        rebuild_end_not_recorded=True,
        during=[_episode(7, "2031-02-01", "illness", None)],
        ended_by=[_episode(4, "2031-03-01"), _episode(5, "2031-03-02", "accident", "knee")],
    )


def _second() -> dict[str, Any]:
    return _buildup(
        start="2031-06-01",
        peak="2031-09-14",
        weeks=105 / 7,
        ctl_start=40.04,
        ctl_peak=61.0,
        steepest_week=-0.3,
        runs_without_load=0,
    )


SECOND_BLOCK = [
    "Build-up 2031-06-01 to peak 2031-09-14: 15.0 weeks",
    "  CTL 40.0 -> 61.0",
    "  steepest week: -0.3",
    "  runs without load: 0",
    "  cost of work at 4:45-5:15/km: HR 146.1 -> 144.7, EF 1.387 -> 1.391 (8 weeks with a value, 4 at each end)",
    "    first: weeks of 2031-01-05..2031-01-26",
    "    last: weeks of 2031-02-02..2031-02-23",
    "  resting HR: 48.0 -> 46.5",
    "  races: none",
    "  during: none",
    "  ended by: no episode",
]


def test_one_block_per_build_up_oldest_first(serve) -> None:
    # Served newest first, which the API never does: the CLI still prints the oldest first.
    api = serve(_body([_second(), _first()]))

    lines = _lines()

    [request] = api.requests
    assert request.method == "GET" and str(request.url) == URL
    assert lines == [RUNNING_ONLY, "", *FIRST_BLOCK, "", *SECOND_BLOCK]
    # weeks is served unrounded (50/7 = 7.142857...) and printed with one decimal.
    assert "7.1 weeks" in lines[2]


@pytest.mark.parametrize("count", [0, 1, 2])
def test_the_running_only_line_is_printed_once(serve, count: int) -> None:
    rows = [_first(), _second()][:count]
    serve(_body(rows))

    lines = _lines()

    assert lines[0] == RUNNING_ONLY
    assert lines.count(RUNNING_ONLY) == 1
    assert sum(line.startswith("Build-up ") for line in lines) == count


@pytest.mark.parametrize(
    ("episodes", "rhr_rows", "expected"),
    [
        pytest.param(5, 100, [], id="both-counted"),
        pytest.param(0, 100, ["no episodes recorded"], id="no-episodes"),
        pytest.param(5, 0, ["no resting HR rows"], id="no-resting-hr"),
        pytest.param(0, 0, ["no episodes recorded", "no resting HR rows"], id="neither"),
    ],
)
def test_no_episodes_and_no_resting_hr_lines(serve, episodes: int, rhr_rows: int, expected: list[str]) -> None:
    row = _buildup()
    if rhr_rows == 0:
        row["resting_hr"] = {"first": _rhr(None, 0, "no_rows"), "last": _rhr(None, 0, "no_rows")}
    serve(_body([row], episodes=episodes, rhr_rows=rhr_rows))

    lines = _lines()

    assert lines[: 2 + len(expected)] == [RUNNING_ONLY, *expected, ""]
    assert lines[2 + len(expected)].startswith("Build-up ")
    for line in ("no episodes recorded", "no resting HR rows"):
        assert lines.count(line) == (1 if line in expected else 0)
    if rhr_rows == 0:
        assert "  resting HR: no rows" in lines


def test_an_ongoing_build_up_prints_through_today(serve) -> None:
    ongoing = _buildup(
        start="2032-03-19",
        peak="2032-10-25",
        weeks=220 / 7,
        ongoing=True,
        through="2032-11-21",
        ctl_start=30.0,
        ctl_peak=58.04,
        ctl_today=52.37,
    )
    serve(_body([_first(), ongoing]))

    lines = _lines()

    block = lines[lines.index("Build-up 2032-03-19 to peak 2032-10-25, ongoing through 2032-11-21: 31.4 weeks") :]
    assert block[1] == "  CTL 30.0 -> 58.0 (today 52.4)"
    assert block[-1] == "  ended by: ongoing"
    # A finished build-up with no episode in its window prints no episode, not ongoing.
    assert lines[lines.index(FIRST_BLOCK[0]) + 1] == "  CTL 30.0 -> 45.3"
    # An ongoing build-up whose fall carries an episode names it.
    ongoing["ended_by"] = [_episode(9, "2032-11-01")]
    serve(_body([ongoing]))
    assert _lines()[-1] == "  ended by: episode 9 (2032-11-01, load injury, calf achilles)"


def test_an_ongoing_build_ups_last_windows_say_they_end_at_the_peak(serve) -> None:
    """An ongoing build-up's last cost-of-work weeks and last resting window end at its CTL peak,
    not at today, so both say so; a finished build-up's print no peak."""
    ongoing = _buildup(
        start="2032-03-19",
        peak="2032-10-25",
        weeks=220 / 7,
        ongoing=True,
        through="2032-11-21",
        ctl_today=52.37,
        resting_hr={"first": _rhr(51.5, 14), "last": _rhr(None, 3, "too_few_days")},
    )
    serve(_body([_second(), ongoing]))

    lines = _lines()

    block = lines[lines.index("Build-up 2032-03-19 to peak 2032-10-25, ongoing through 2032-11-21: 31.4 weeks") :]
    assert block[5:8] == [
        "    first: weeks of 2031-01-05..2031-01-26",
        "    last, to the peak 2032-10-25: weeks of 2031-02-02..2031-02-23",
        "  resting HR: 51.5 -> too few days (3 days), last to the peak 2032-10-25",
    ]
    finished = lines[lines.index(SECOND_BLOCK[0]) : lines.index(block[0])]
    assert not any("to the peak" in line for line in finished)


def test_the_no_strap_reason_uses_the_response_commands_words() -> None:
    """The athlete ruled the words for a week with no 1 s chest-strap run on 2026-11-20, for
    ``runcoach response``; the build-up report says the same."""
    from runcoach_cli.commands import response

    assert response.reason_note("no_strap_1hz", 2).endswith(", " + buildups.COST_REASONS["no_strap_weeks"])


@pytest.mark.parametrize(
    ("reason", "n", "text"),
    [
        pytest.param("too_few_weeks", 1, "unavailable, too few weeks (1 week with a value)", id="too-few"),
        pytest.param(
            "not_saved", 0, "unavailable, not saved: run runcoach response fill (0 weeks with a value)", id="not-saved"
        ),
        pytest.param(
            "no_strap_weeks", 0, "unavailable, none with a chest strap at 1 s (0 weeks with a value)", id="no-strap"
        ),
    ],
)
def test_unavailable_cost_of_work_prints_its_reason(serve, reason: str, n: int, text: str) -> None:
    row = _buildup(
        cost_of_work=_cost(n, reason),
        resting_hr={"first": _rhr(51.5, 14), "last": _rhr(None, 3, "too_few_days")},
        steepest_week=None,
    )
    serve(_body([row]))

    lines = _lines()

    assert f"  cost of work at 4:45-5:15/km: {text}" in lines
    assert "  resting HR: 51.5 -> too few days (3 days)" in lines
    assert "  steepest week: none (under 7 days)" in lines


def test_a_window_with_no_stored_readings_says_so(serve) -> None:
    """A window the store holds no resting heart rate for, inside a build-up that has some, says so
    in the athlete's words (ruled 2026-11-29) rather than counting zero days."""
    row = _buildup(resting_hr={"first": _rhr(51.5, 14), "last": _rhr(None, 0, "too_few_days")})
    serve(_body([row]))

    lines = _lines()

    assert "  resting HR: 51.5 -> no resting HR stored for these days" in lines
    assert not any("too few days" in line for line in lines)


@pytest.mark.parametrize("days", [1, 2, 6])
def test_a_window_with_a_few_readings_still_says_too_few_days(serve, days: int) -> None:
    """One or more stored days below the bar keep the count; only an empty window changes words."""
    row = _buildup(resting_hr={"first": _rhr(None, days, "too_few_days"), "last": _rhr(52.0, 14)})
    serve(_body([row]))

    lines = _lines()

    unit = "day" if days == 1 else "days"
    assert f"  resting HR: too few days ({days} {unit}) -> 52.0" in lines
    assert not any("no resting HR stored" in line for line in lines)


@pytest.mark.parametrize(
    ("args", "sent"),
    [
        pytest.param([], {}, id="no-option"),
        pytest.param(["--since", "2031-01-01"], {"from": "2031-01-01"}, id="since"),
        pytest.param(["--until", "2031-12-31"], {"to": "2031-12-31"}, id="until"),
        pytest.param(
            ["--since", "2031-01-01", "--until", "2031-12-31"], {"from": "2031-01-01", "to": "2031-12-31"}, id="both"
        ),
        # The CLI parses no date: what is typed is sent, for the API to screen.
        pytest.param(["--since", "2031-1-1"], {"from": "2031-1-1"}, id="as-typed"),
        pytest.param(["--until", ""], {"to": ""}, id="an-empty-until-is-sent"),
    ],
)
def test_since_and_until_are_passed(serve, args: list[str], sent: dict[str, str]) -> None:
    api = serve(_body([]))

    result = runner.invoke(app, ["buildups", *args])

    assert result.exit_code == 0, result.output
    [request] = api.requests
    assert request.url.path == "/metrics/buildups"
    assert dict(request.url.params) == sent
    # The list call's timeout, as the other report commands wait.
    assert set(request.extensions["timeout"].values()) == {api_client.LIST_TIMEOUT}


def test_a_422_prints_the_api_detail(serve) -> None:
    detail = [
        {
            "type": "value_error",
            "loc": ["query", "from"],
            "msg": "Value error, 'from' (2031-12-31) is after 'to' (2031-01-01)",
            "input": "2031-12-31",
        }
    ]
    api = serve(respond=lambda request: httpx.Response(422, json={"detail": detail}))

    result = runner.invoke(app, ["buildups", "--since", "2031-12-31", "--until", "2031-01-01"])

    assert result.exit_code == 1, result.output
    assert dict(api.requests[0].url.params) == {"from": "2031-12-31", "to": "2031-01-01"}
    assert result.output.strip() == (
        "Error: API returned 422: query.from: Value error, 'from' (2031-12-31) is after 'to' (2031-01-01)"
    )
    assert RUNNING_ONLY not in result.output


@pytest.mark.parametrize(
    ("respond", "expected"),
    [
        pytest.param(lambda r: httpx.Response(404, json={"detail": "Not Found"}), f"Error: {NO_ROUTE}", id="404"),
        pytest.param(
            lambda r: httpx.Response(500, json={"detail": "session 12 has no load row"}),
            "Error: API returned 500: session 12 has no load row",
            id="500",
        ),
    ],
)
def test_other_failures_exit_non_zero(serve, respond, expected: str) -> None:
    serve(respond=respond)

    result = runner.invoke(app, ["buildups"])

    assert result.exit_code == 1, result.output
    assert result.output.strip() == expected


def test_an_unreachable_api_prints_what_the_other_commands_print(serve) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    serve(respond=refuse)

    result = runner.invoke(app, ["buildups"])

    assert result.exit_code == 1, result.output
    assert result.output.strip() == (
        "Error: could not reach API at http://example.test. Is it running? Start it with `runcoach-api`."
    )


@pytest.mark.parametrize("provisional", [False, True])
def test_an_empty_list_says_so(serve, provisional: bool) -> None:
    serve(_body([], provisional=provisional))

    lines = _lines()

    expected = [RUNNING_ONLY, "No build-ups in this range"]
    if provisional:
        expected.append("The whole history lies in the load chart's first 42 days, which are provisional")
    assert lines == expected


def _broken(**changes: Any) -> dict[str, Any]:
    return _body([_buildup(**changes)])


@pytest.mark.parametrize(
    "body",
    [
        pytest.param([], id="not-an-object"),
        pytest.param({"buildups": []}, id="no-counts"),
        pytest.param(_body(None), id="buildups-not-a-list"),  # type: ignore[arg-type]
        pytest.param(_body(["2031-01-05"]), id="a-row-not-an-object"),
        pytest.param(_broken(weeks="7.1"), id="weeks-in-quotes"),
        pytest.param(_broken(ctl_peak=None), id="a-null-ctl"),
        pytest.param(_broken(ongoing=True), id="ongoing-without-through"),
        pytest.param(_broken(cost_of_work={"first": None}), id="cost-without-keys"),
        pytest.param(_broken(cost_of_work=_cost(1, "a_new_reason")), id="an-unknown-reason"),
        pytest.param(_broken(races=[{"date": "2031-02-20"}]), id="a-race-without-keys"),
        pytest.param(_broken(during=[{"episode_id": 1}]), id="an-episode-without-keys"),
        pytest.param(_broken(runs_without_load=True), id="a-count-that-is-true"),
    ],
)
def test_a_malformed_body_is_reported_not_raised(serve, body: Any) -> None:
    serve(respond=lambda request: httpx.Response(200, json=body))

    result = runner.invoke(app, ["buildups"])

    assert result.exit_code == 1, result.output
    assert "the API's response could not be understood" in result.output
    assert "Build-up " not in result.output and RUNNING_ONLY not in result.output


def test_the_command_is_registered_as_buildups() -> None:
    [registered] = [info for info in app.registered_commands if info.name == "buildups"]
    assert registered.callback is buildups.buildups
    command = typer.main.get_command(app).commands["buildups"]  # type: ignore[attr-defined]
    assert {param.name: param.opts for param in command.params} == {"since": ["--since"], "until": ["--until"]}
