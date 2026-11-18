"""Tests for ``runcoach resting-hr`` (F036 AC10, reference section 5), against a mocked API.

The API is an ``httpx.MockTransport`` serving bodies shaped as the served ``GET /resting-hr``:
200 with ``{"rows": [...]}``, each row with the route's eight keys; 422 with FastAPI's ``detail``
list for a refused ``since`` or ``until``; 404 ``{"detail": "Not Found"}`` as an API without the
route answers; and the bare 500 every route gives for a store error.

Every value served here is made up: the serials, the figures, the reading times and the days
(all in 2032, a year no fixture file has a reading in). The two watch names are the decoder's
names for the two watch models; ``a_much_longer_watch_name`` is no watch's.

**The layout these tests pin.** A row line is
``<day>  <watch>  day <day figure>  7-day <7-day average>``, then ``  not final`` on a not-final
row only. The watch is padded on the right to 11 characters, or to the longest watch name printed
when one is longer; each figure is right-aligned in 3 characters; a null 7-day average is ``-``.

**Adversarial probe table** (rule adversarial-input-probes-are-a-task-deliverable): the inputs the
command reads, each driven through the command.

| rows served, options | result | test |
|---|---|---|
| 30 days, 31 rows (two watches on one day), no option | every row, no ``Showing`` line: days are counted, not rows | ``test_thirty_days_or_fewer_print_every_row_and_no_showing_line`` |
| 31 days, 33 rows, no option; two watches on the 30th-newest day and on the oldest | ``Showing the newest 30 of 31 days``, both rows of the 30th-newest day, neither of the oldest | ``test_more_than_thirty_days_print_the_newest_thirty_under_a_showing_line`` |
| 31 days, ``--since`` the oldest day; ``--until`` alone; both | every row, no ``Showing`` line | ``test_an_option_prints_every_row_whatever_the_count`` |
| 31 days, no option, the oldest day not final | the day is not printed, the footer counts it and ``Not final:`` names it | ``test_the_footer_counts_every_row_of_the_call`` |
| three not-final days served oldest first, as the API serves them | the days newest first | ``test_the_not_final_line_names_the_newest_days_first`` |
| two not-final rows on one day (two watches); rows served newest first | the day named once; the days newest first | ``test_the_not_final_line_names_each_day_once_newest_first`` |
| 10, 11 and 12 not-final days | the ten newest and no more; then ``and 1 more``; then ``and 2 more`` | ``test_more_than_ten_not_final_days_name_the_ten_newest_and_k_more`` |
| ``--since`` before eight old not-final days and three recent ones | the three recent days first, then seven old ones and ``and 1 more`` | ``test_eight_old_not_final_days_and_three_recent_name_the_three_recent_first`` |
| a 7-day figure of null; a 7-day figure of 0 | ``-`` in its column; ``0`` | ``test_a_null_7day_average_prints_a_dash`` |
| a three-digit figure, a one-digit figure | right-aligned in the same 3 characters | ``test_one_line_per_row_with_day_watch_and_both_figures`` |
| a watch name longer than 11 characters | every line's watch column widens to it | ``test_a_longer_watch_name_widens_the_column_for_every_line`` |
| ``--since`` or ``--until`` that is no date, has spaces, or is empty | sent as typed; an empty value is sent, not dropped | ``test_since_and_until_are_sent_as_given`` |
| ``rows: []``, with and without an option | the one line on where rows come from, no footer | ``test_an_empty_result_says_where_the_rows_come_from`` |
| 422 | the API's reason on its parameter, exit 1, no row | ``test_a_refused_date_prints_the_reason_and_exits_non_zero`` |
| 404 | the update-the-API line, exit 1 | ``test_an_api_without_the_route_says_to_update_it`` |
| 500 | ``API returned 500`` and the body, exit 1, not the empty-result line | ``test_a_store_error_prints_the_status_and_exits_non_zero`` |
| no connection, a read that times out, a read that breaks | the line every command prints, exit 1 | ``test_an_unreachable_api_prints_what_the_other_commands_print`` |
| any call | waits the list call's 30 s, not the shared client's 5 s | ``test_the_call_waits_the_list_timeout`` |
| a body that is not ``{"rows": [objects]}``, a row without a key, a day that is not a date written as YYYY-MM-DD, a state that is neither word, a figure that is not a whole number | reported as not understood, exit 1, no row line | ``test_a_malformed_body_is_reported_not_raised`` |
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, timedelta
from typing import Any

import httpx
import pytest
import typer
from runcoach_cli import api_client
from runcoach_cli.commands import resting_hr
from runcoach_cli.main import app
from typer.testing import CliRunner

runner = CliRunner()

pytestmark = pytest.mark.usefixtures("prewritten_config")

URL = "http://example.test/resting-hr"

EMPTY_LINE = (
    "No daily resting HR rows: they come from `runcoach import` of the Garmin export and from `runcoach sync`."
)
NO_ROUTE = "the API does not serve daily resting HR: update it and restart the API"

# Two made-up watches: (the watch name, a made-up serial).
NEW_WATCH = ("fr945_lte", 1111111)
OLD_WATCH = ("fr235", 2222222)

FIRST_DAY = date(2032, 1, 1)


def _days(count: int) -> list[str]:
    """``count`` consecutive days from 2032-01-01, oldest first."""
    return [(FIRST_DAY + timedelta(days=offset)).isoformat() for offset in range(count)]


def _row(
    day: str,
    watch: tuple[str, int] = NEW_WATCH,
    state: str = "settled",
    bpm: int = 48,
    avg: int | None = 50,
) -> dict[str, Any]:
    """One row as ``GET /resting-hr`` serves it."""
    name, serial = watch
    return {
        "day": day,
        "watch_serial": serial,
        "watch": name,
        "state": state,
        "garmin_day_bpm": bpm,
        "garmin_7day_avg_bpm": avg,
        "reading_time": f"{day}T23:00:00Z",
        "utc_offset_s": 3600,
    }


def _line(row: dict[str, Any], width: int = 11) -> str:
    """The line the layout above gives one served row."""
    avg = "-" if row["garmin_7day_avg_bpm"] is None else str(row["garmin_7day_avg_bpm"])
    line = f"{row['day']}  {row['watch']:<{width}}  day {row['garmin_day_bpm']:>3}  7-day {avg:>3}"
    return line + ("  not final" if row["state"] == "not_final" else "")


class _Recorder:
    def __init__(self, respond: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[httpx.Request] = []
        self._respond = respond

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._respond(request)


@pytest.fixture
def serve(install_mock_client) -> Callable[..., _Recorder]:
    """``serve(rows)`` answers every request 200 with those rows; ``serve(respond=...)`` answers
    with the handler given. Either way the requests are recorded."""

    def _serve(rows: list[dict[str, Any]] | None = None, respond=None) -> _Recorder:
        recorder = _Recorder(respond or (lambda request: httpx.Response(200, json={"rows": rows})))
        install_mock_client(recorder)
        return recorder

    return _serve


def _listing(*args: str) -> list[str]:
    result = runner.invoke(app, ["resting-hr", *args])
    assert result.exit_code == 0, result.output
    return result.output.splitlines()


def _footer(rows: list[dict[str, Any]]) -> str:
    not_final = sum(row["state"] == "not_final" for row in rows)
    return f"Rows: {len(rows)} ({len(rows) - not_final} settled, {not_final} not final)"


# --- row lines ---------------------------------------------------------------------------------


def test_one_line_per_row_with_day_watch_and_both_figures(serve) -> None:
    rows = [
        _row("2032-02-03", NEW_WATCH, bpm=48, avg=50),
        _row("2032-02-03", OLD_WATCH, bpm=61, avg=57),
        _row("2032-02-04", NEW_WATCH, bpm=102, avg=9),
    ]
    api = serve(rows)

    lines = _listing()

    [request] = api.requests
    assert request.method == "GET"
    assert str(request.url) == URL
    # The layout, typed out: day, watch, the day figure, the 7-day average.
    assert lines == [
        "2032-02-03  fr945_lte    day  48  7-day  50",
        "2032-02-03  fr235        day  61  7-day  57",
        "2032-02-04  fr945_lte    day 102  7-day   9",
        "Rows: 3 (3 settled, 0 not final)",
    ]
    # Two watches line up: each figure sits in the same columns on every row line.
    assert {line.index("day ") for line in lines[:3]} == {25}
    assert {line.index("7-day ") for line in lines[:3]} == {34}
    assert {len(line) for line in lines[:3]} == {43}
    # The helper the other tests build their expected lines with gives the same lines.
    assert [_line(row) for row in rows] == lines[:3]


def test_a_null_7day_average_prints_a_dash(serve) -> None:
    rows = [
        _row("2032-02-03", bpm=47, avg=None),
        _row("2032-02-04", bpm=47, avg=51),
        _row("2032-02-05", bpm=47, avg=0),
    ]
    serve(rows)

    lines = _listing()

    # Only a null is a dash: a 7-day figure of 0, which the store keeps as written, prints as 0.
    assert lines[:3] == [
        "2032-02-03  fr945_lte    day  47  7-day   -",
        "2032-02-04  fr945_lte    day  47  7-day  51",
        "2032-02-05  fr945_lte    day  47  7-day   0",
    ]
    # The dash sits where the figure's last digit sits; the row is counted like any other.
    assert lines[0].rindex("-") == len(lines[1]) - 1
    assert lines[3] == "Rows: 3 (3 settled, 0 not final)"


def test_not_final_is_printed_on_a_not_final_row_only(serve) -> None:
    rows = [
        _row("2032-02-03", NEW_WATCH, "settled"),
        _row("2032-02-03", OLD_WATCH, "not_final", bpm=60, avg=58),
        _row("2032-02-04", NEW_WATCH, "settled"),
    ]
    serve(rows)

    lines = _listing()

    assert lines[:3] == [
        "2032-02-03  fr945_lte    day  48  7-day  50",
        "2032-02-03  fr235        day  60  7-day  58  not final",
        "2032-02-04  fr945_lte    day  48  7-day  50",
    ]
    assert ["not final" in line for line in lines[:3]] == [False, True, False]
    # A settled row line ends at its figure: no word and no padding after it.
    assert all(line == line.rstrip() and line[-1].isdigit() for line in (lines[0], lines[2]))
    assert lines[3:] == ["Rows: 3 (2 settled, 1 not final)", "Not final: 2032-02-03"]


def test_a_longer_watch_name_widens_the_column_for_every_line(serve) -> None:
    long_watch = ("a_much_longer_watch_name", 3333333)
    rows = [_row("2032-02-03", NEW_WATCH), _row("2032-02-03", long_watch, "not_final", bpm=55, avg=None)]
    serve(rows)

    lines = _listing()

    assert lines[:2] == [
        "2032-02-03  fr945_lte                 day  48  7-day  50",
        "2032-02-03  a_much_longer_watch_name  day  55  7-day   -  not final",
    ]
    assert lines[:2] == [_line(row, width=len(long_watch[0])) for row in rows]
    assert len({line.index("  day ") for line in lines[:2]}) == 1


# --- the 30-day default ------------------------------------------------------------------------


def test_thirty_days_or_fewer_print_every_row_and_no_showing_line(serve) -> None:
    days = _days(30)
    # 31 rows on 30 days: the oldest day has two watches. Days are counted, not rows.
    rows = [_row(days[0], NEW_WATCH), _row(days[0], OLD_WATCH)] + [_row(day) for day in days[1:]]
    assert (len(rows), len({row["day"] for row in rows})) == (31, 30)
    serve(rows)

    lines = _listing()

    assert lines == [*[_line(row) for row in rows], "Rows: 31 (31 settled, 0 not final)"]
    assert not any("Showing" in line for line in lines)


def test_more_than_thirty_days_print_the_newest_thirty_under_a_showing_line(serve) -> None:
    days = _days(31)
    oldest, thirtieth_newest = days[0], days[1]
    # The oldest day's second watch has a longer name than any printed: a row that is not printed
    # does not widen the watch column.
    rows = (
        [_row(oldest, NEW_WATCH), _row(oldest, ("a_much_longer_watch_name", 3333333))]
        + [_row(thirtieth_newest, NEW_WATCH), _row(thirtieth_newest, OLD_WATCH, bpm=62, avg=59)]
        + [_row(day, bpm=40 + index, avg=45 + index) for index, day in enumerate(days[2:])]
    )
    assert (len(rows), len({row["day"] for row in rows})) == (33, 31)
    api = serve(rows)

    lines = _listing()

    # No option: the command asks for every row and cuts the listing itself.
    [request] = api.requests
    assert str(request.url) == URL
    assert lines[0] == "Showing the newest 30 of 31 days"
    # Every row of the newest 30 days, both watches of the 30th-newest day among them, in the
    # API's order; neither row of the oldest day.
    assert lines[1:-1] == [_line(row) for row in rows[2:]]
    assert len(lines[1:-1]) == 31
    assert not any(line.startswith(oldest) for line in lines)
    assert sum(line.startswith(thirtieth_newest) for line in lines) == 2
    assert lines[-1] == "Rows: 33 (33 settled, 0 not final)"


def test_the_newest_thirty_are_chosen_by_day_whatever_order_the_rows_come_in(serve) -> None:
    days = _days(40)
    # Newest first, which the API never serves: the cut is by day, the lines stay in served order.
    rows = [_row(day) for day in reversed(days)]
    serve(rows)

    lines = _listing()

    assert lines[0] == "Showing the newest 30 of 40 days"
    assert lines[1:-1] == [_line(row) for row in rows[:30]]
    assert [line[:10] for line in lines[1:-1]] == list(reversed(days[10:]))
    assert lines[-1] == "Rows: 40 (40 settled, 0 not final)"


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(["--since", "2032-01-01"], id="since-the-oldest-day"),
        pytest.param(["--until", "2032-01-31"], id="until"),
        pytest.param(["--since", "2032-01-01", "--until", "2032-01-31"], id="both"),
    ],
)
def test_an_option_prints_every_row_whatever_the_count(serve, args: list[str]) -> None:
    days = _days(31)
    assert (days[0], days[-1]) == ("2032-01-01", "2032-01-31")
    rows = [_row(day) for day in days]
    serve(rows)

    lines = _listing(*args)

    assert lines == [*[_line(row) for row in rows], "Rows: 31 (31 settled, 0 not final)"]
    assert not any("Showing" in line for line in lines)
    # The same rows with no option are cut to the newest 30 days.
    assert _listing()[0] == "Showing the newest 30 of 31 days"


# --- the footer --------------------------------------------------------------------------------


def test_the_footer_counts_every_row_of_the_call(serve) -> None:
    days = _days(31)
    oldest = days[0]
    rows = [_row(oldest, NEW_WATCH, "not_final"), _row(oldest, OLD_WATCH)] + [_row(day) for day in days[1:]]
    serve(rows)

    lines = _listing()

    assert lines[0] == "Showing the newest 30 of 31 days"
    # The oldest day is not printed ...
    assert lines[1:31] == [_line(row) for row in rows[2:]]
    assert not any(line.startswith(oldest) for line in lines)
    # ... and the footer counts its two rows and names it: 32 rows, 30 of them shown.
    assert lines[31:] == ["Rows: 32 (31 settled, 1 not final)", f"Not final: {oldest}"]


def test_the_not_final_line_names_the_newest_days_first(serve) -> None:
    # Served oldest first, as the API serves its rows; the line names the newest day first.
    rows = [
        _row("2032-04-01", NEW_WATCH, "not_final"),
        _row("2032-04-02", NEW_WATCH, "settled"),
        _row("2032-04-03", NEW_WATCH, "not_final"),
        _row("2032-04-06", NEW_WATCH, "not_final"),
    ]
    serve(rows)

    lines = _listing()

    assert lines[:4] == [_line(row) for row in rows]
    assert lines[4:] == [
        "Rows: 4 (1 settled, 3 not final)",
        "Not final: 2032-04-06, 2032-04-03, 2032-04-01",
    ]


def test_the_not_final_line_names_each_day_once_newest_first(serve) -> None:
    # Served newest first, and both watches not final on 2032-03-05.
    rows = [
        _row("2032-03-09", NEW_WATCH, "not_final"),
        _row("2032-03-07", NEW_WATCH, "settled"),
        _row("2032-03-05", NEW_WATCH, "not_final"),
        _row("2032-03-05", OLD_WATCH, "not_final"),
        _row("2032-03-02", OLD_WATCH, "not_final"),
    ]
    serve(rows)

    lines = _listing()

    # The row lines keep the served order; the days of the last line are newest first, each once.
    assert lines[:5] == [_line(row) for row in rows]
    assert lines[5:] == [
        "Rows: 5 (1 settled, 4 not final)",
        "Not final: 2032-03-09, 2032-03-05, 2032-03-02",
    ]


@pytest.mark.parametrize(
    ("not_final_days", "ending"),
    [
        pytest.param(10, "", id="ten"),
        pytest.param(11, " and 1 more", id="eleven"),
        pytest.param(12, " and 2 more", id="twelve"),
    ],
)
def test_more_than_ten_not_final_days_name_the_ten_newest_and_k_more(
    serve, not_final_days: int, ending: str
) -> None:
    days = _days(14)
    # Two settled days first, then the not-final ones, the newest of them on two watches.
    newest = days[1 + not_final_days]
    rows = [_row(day) for day in days[:2]]
    rows += [_row(day, state="not_final") for day in days[2 : 1 + not_final_days]]
    rows += [_row(newest, NEW_WATCH, "not_final"), _row(newest, OLD_WATCH, "not_final")]
    serve(rows)

    lines = _listing()

    named = days[2 : 2 + not_final_days][::-1][:10]
    assert len(named) == 10 and named[0] == newest
    assert lines[-2] == f"Rows: {len(rows)} (2 settled, {not_final_days + 1} not final)"
    # The ten newest not-final days, newest first, then how many more days (not rows) there are.
    assert lines[-1] == "Not final: " + ", ".join(named) + ending
    assert lines[-1].count("2032-") == 10


def test_eight_old_not_final_days_and_three_recent_name_the_three_recent_first(serve) -> None:
    # Eight old days that no file will close, and three recent ones a sync can still settle; the
    # API serves them oldest first, a settled day between the two groups.
    old = ["2030-06-07", "2030-09-01", "2030-11-12", "2031-01-05", "2031-03-03", "2031-05-20", "2031-07-22", "2031-08-30"]
    recent = ["2032-05-10", "2032-05-12", "2032-05-13"]
    rows = [_row(day, state="not_final") for day in old]
    rows += [_row("2032-05-01")]
    rows += [_row(day, state="not_final") for day in recent]
    api = serve(rows)

    lines = _listing("--since", "2030-01-01")

    assert dict(api.requests[0].url.params) == {"since": "2030-01-01"}
    assert lines[: len(rows)] == [_line(row) for row in rows]
    assert lines[-2] == "Rows: 12 (1 settled, 11 not final)"
    # The three recent days first, newest first, then the seven newest old days; the oldest is
    # counted in ``and 1 more``.
    assert lines[-1] == (
        "Not final: 2032-05-13, 2032-05-12, 2032-05-10, 2031-08-30, 2031-07-22, 2031-05-20, "
        "2031-03-03, 2031-01-05, 2030-11-12, 2030-09-01 and 1 more"
    )


def test_no_not_final_row_prints_no_not_final_line(serve) -> None:
    rows = [_row("2032-02-03", NEW_WATCH), _row("2032-02-03", OLD_WATCH)]
    serve(rows)

    lines = _listing()

    assert lines == [*[_line(row) for row in rows], "Rows: 2 (2 settled, 0 not final)"]
    assert not any(line.startswith("Not final") for line in lines)


# --- empty, refused, an API without the route, errors ----------------------------------------------


@pytest.mark.parametrize(
    "args",
    [
        pytest.param([], id="no-option"),
        pytest.param(["--since", "2032-01-01", "--until", "2032-01-31"], id="a-range"),
    ],
)
def test_an_empty_result_says_where_the_rows_come_from(serve, args: list[str]) -> None:
    serve([])

    lines = _listing(*args)

    assert lines == [EMPTY_LINE]
    assert "`runcoach import` of the Garmin export" in lines[0] and "`runcoach sync`" in lines[0]


def test_a_refused_date_prints_the_reason_and_exits_non_zero(serve) -> None:
    detail = [
        {
            "type": "value_error",
            "loc": ["query", "since"],
            "msg": "Value error, '2032-1-5' is not a YYYY-MM-DD date",
            "input": "2032-1-5",
        }
    ]
    api = serve(respond=lambda request: httpx.Response(422, json={"detail": detail}))

    result = runner.invoke(app, ["resting-hr", "--since", "2032-1-5"])

    assert result.exit_code == 1, result.output
    assert dict(api.requests[0].url.params) == {"since": "2032-1-5"}
    assert "API returned 422: query.since: Value error, '2032-1-5' is not a YYYY-MM-DD date" in result.output
    assert "Rows:" not in result.output and EMPTY_LINE not in result.output


def test_an_api_without_the_route_says_to_update_it(serve) -> None:
    api = serve(respond=lambda request: httpx.Response(404, json={"detail": "Not Found"}))

    result = runner.invoke(app, ["resting-hr"])

    assert result.exit_code == 1, result.output
    assert len(api.requests) == 1
    assert result.output.strip() == f"Error: {NO_ROUTE}"


def test_a_store_error_prints_the_status_and_exits_non_zero(serve) -> None:
    """A 5xx is reported as every read command reports it: the status and the body, exit 1. It is
    never read as an empty result."""
    serve(respond=lambda request: httpx.Response(500, text="Internal Server Error"))

    result = runner.invoke(app, ["resting-hr"])

    assert result.exit_code == 1, result.output
    assert result.output.strip() == "Error: API returned 500: Internal Server Error"
    assert EMPTY_LINE not in result.output and NO_ROUTE not in result.output


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ReadTimeout, httpx.ReadError])
def test_an_unreachable_api_prints_what_the_other_commands_print(serve, error) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise error("refused", request=request)

    serve(respond=refuse)

    result = runner.invoke(app, ["resting-hr"])

    assert result.exit_code == 1, result.output
    assert result.output.strip() == (
        "Error: could not reach API at http://example.test. Is it running? Start it with `runcoach-api`."
    )


def test_the_call_waits_the_list_timeout(serve) -> None:
    # The route serves every stored row of the range in one unpaged body, so the call carries the
    # list call's timeout, read where httpx resolves it (request.extensions["timeout"]).
    api = serve([_row("2032-02-03")])

    _listing()

    [request] = api.requests
    assert set(request.extensions["timeout"].values()) == {api_client.LIST_TIMEOUT}
    assert api_client.LIST_TIMEOUT == 30.0


def _without(key: str) -> dict[str, Any]:
    row = _row("2032-02-03")
    del row[key]
    return row


def _with(**changes: Any) -> dict[str, Any]:
    row = _row("2032-02-03")
    row.update(changes)
    return row


@pytest.mark.parametrize(
    "body",
    [
        pytest.param([], id="body-not-an-object"),
        pytest.param({"items": []}, id="no-rows-key"),
        pytest.param({"rows": None}, id="rows-not-a-list"),
        pytest.param({"rows": ["2032-02-03"]}, id="row-not-an-object"),
        pytest.param({"rows": [_without("day")]}, id="no-day"),
        pytest.param({"rows": [_without("watch")]}, id="no-watch"),
        pytest.param({"rows": [_without("state")]}, id="no-state"),
        pytest.param({"rows": [_without("garmin_day_bpm")]}, id="no-day-figure"),
        pytest.param({"rows": [_without("garmin_7day_avg_bpm")]}, id="no-7day-key"),
        pytest.param({"rows": [_with(state="final")]}, id="a-state-that-is-neither-word"),
        pytest.param({"rows": [_with(state=None)]}, id="a-null-state"),
        pytest.param({"rows": [_with(day=20320203)]}, id="a-day-that-is-a-number"),
        pytest.param({"rows": [_with(day="2032-2-3")]}, id="a-day-not-zero-padded"),
        pytest.param({"rows": [_with(day="20320203")]}, id="a-day-without-dashes"),
        pytest.param({"rows": [_with(day="2032-02-30")]}, id="a-day-no-month-has"),
        pytest.param({"rows": [_with(day="2032-02-03T00:00:00")]}, id="a-day-with-a-time"),
        pytest.param({"rows": [_with(day="")]}, id="an-empty-day"),
        pytest.param({"rows": [_with(watch=None)]}, id="a-null-watch"),
        pytest.param({"rows": [_with(garmin_day_bpm=None)]}, id="a-null-day-figure"),
        pytest.param({"rows": [_with(garmin_day_bpm="48")]}, id="a-day-figure-in-quotes"),
        pytest.param({"rows": [_with(garmin_day_bpm=48.5)]}, id="a-day-figure-with-a-fraction"),
        pytest.param({"rows": [_with(garmin_day_bpm=True)]}, id="a-day-figure-that-is-true"),
        pytest.param({"rows": [_with(garmin_7day_avg_bpm="50")]}, id="a-7day-figure-in-quotes"),
        pytest.param({"rows": [_row("2032-02-02"), _without("state")]}, id="a-good-row-then-a-bad-one"),
    ],
)
def test_a_malformed_body_is_reported_not_raised(serve, body: Any) -> None:
    serve(respond=lambda request: httpx.Response(200, json=body))

    result = runner.invoke(app, ["resting-hr"])

    assert result.exit_code == 1, result.output
    assert "the API's response could not be understood" in result.output
    # Nothing of a listing is printed beside the error: no row line, no footer.
    assert len(result.output.strip().splitlines()) == 1
    assert "Rows:" not in result.output and "2032-02-02" not in result.output


def test_a_body_that_is_not_json_is_reported_not_raised(serve) -> None:
    serve(respond=lambda request: httpx.Response(200, text="<html>not the API</html>"))

    result = runner.invoke(app, ["resting-hr"])

    assert result.exit_code == 1, result.output
    assert "the API's response could not be understood" in result.output


# --- the options and the registration ----------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "sent"),
    [
        pytest.param([], {}, id="no-option"),
        pytest.param(["--since", "2032-01-05"], {"since": "2032-01-05"}, id="since"),
        pytest.param(["--until", "2032-01-09"], {"until": "2032-01-09"}, id="until"),
        pytest.param(
            ["--since", "2032-01-05", "--until", "2032-01-09"],
            {"since": "2032-01-05", "until": "2032-01-09"},
            id="both",
        ),
        # The CLI parses no date: what is typed is what is sent, for the API to screen.
        pytest.param(["--since", "2032-1-5"], {"since": "2032-1-5"}, id="not-zero-padded"),
        pytest.param(["--until", "last week"], {"until": "last week"}, id="words"),
        pytest.param(["--since", " 2032-01-05 "], {"since": " 2032-01-05 "}, id="spaces-kept"),
        pytest.param(
            ["--since", "2032-01-09", "--until", "2032-01-05"],
            {"since": "2032-01-09", "until": "2032-01-05"},
            id="since-after-until",
        ),
        pytest.param(["--since", ""], {"since": ""}, id="an-empty-since-is-sent"),
        pytest.param(["--until", ""], {"until": ""}, id="an-empty-until-is-sent"),
    ],
)
def test_since_and_until_are_sent_as_given(serve, args: list[str], sent: dict[str, str]) -> None:
    api = serve([])

    result = runner.invoke(app, ["resting-hr", *args])

    assert result.exit_code == 0, result.output
    [request] = api.requests
    assert request.method == "GET"
    assert request.url.path == "/resting-hr"
    assert dict(request.url.params) == sent
    assert list(request.url.params.multi_items()) == list(sent.items())
    if not sent:
        assert str(request.url) == URL


def test_the_command_is_registered_as_resting_hr() -> None:
    commands = typer.main.get_command(app).commands  # type: ignore[attr-defined]

    assert "resting-hr" in commands
    command = commands["resting-hr"]
    # The name is registered once, on this module's function (Typer wraps it into the callback).
    [registered] = [info for info in app.registered_commands if info.name == "resting-hr"]
    assert registered.callback is resting_hr.resting_hr
    assert {param.name: param.opts for param in command.params} == {"since": ["--since"], "until": ["--until"]}
    assert all(not param.required for param in command.params)

    listed = runner.invoke(app, ["--help"], terminal_width=200)
    assert listed.exit_code == 0, listed.output
    assert "resting-hr" in listed.output
    shown = runner.invoke(app, ["resting-hr", "--help"], terminal_width=200)
    assert shown.exit_code == 0, shown.output
    assert "--since" in shown.output and "--until" in shown.output
