"""``runcoach resting-hr`` against the served app (F036 AC10, the against-the-app half).

The command runs through Typer's ``CliRunner`` on the harness in ``tests/support/against_app.py``:
``runcoach_cli.api_client.client`` is a ``TestClient(app)``, so ``GET /resting-hr`` answers on the
isolated store (the autouse ``isolated_data_dir``). The rows are made by posting monitoring files to
``POST /sessions``, never by writing the table. The autouse ``_no_network`` refuses every socket
connection off the loopback.

Two kinds of file are posted:

- the trimmed fixtures of AC10's two days. Their expected figures are read from the pinned table of
  ``test_daily_resting_hr_rule.py``, which was written from the files before any route or command
  existed; nothing of a reading is typed here but AC10's own days, watch names and footer lines;
- files built by ``support/monitoring_fit.py`` for a made-up watch (the profile's number for the
  name ``fr235``, a made-up serial) on made-up days of 2031, each with one reading at local
  midnight, which closes the day before it: settled.

The row layout is the one ``runcoach-cli/tests/test_resting_hr_command.py`` pins with typed-out
lines; ``_line`` spells it again here, since the two test trees cannot import each other.
"""

from __future__ import annotations

import importlib.util
import socket
import sys
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest

TESTS = Path(__file__).parent
MONITORING = TESTS / "fixtures" / "monitoring"
SUPPORT = TESTS / "support"
PATH = "/resting-hr"


def _load_by_path(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


against_app = _load_by_path("against_app", SUPPORT / "against_app.py")
built = _load_by_path("monitoring_fit", SUPPORT / "monitoring_fit.py")
# The rule's test module, for its pinned table only; none of its tests is collected from here.
rule_pins = _load_by_path("daily_resting_hr_rule_pins", TESTS / "test_daily_resting_hr_rule.py")

cli_against_app = against_app.cli_against_app
_run = against_app._run

#: watch name -> serial, from the rule's pinned table.
SERIAL: dict[str, int] = dict([rule_pins.FR235, rule_pins.FR945])

#: AC10's four rows: (fixture, day, watch). Posted in this order, which is not the served one.
AC10_POSTED = (
    ("rhr_fr235_daytime_only", "2023-01-02", "fr235"),
    ("rhr_two_watches_fr235", "2022-12-25", "fr235"),
    ("rhr_fr945_same_day_settled", "2023-01-02", "fr945_lte"),
    ("rhr_two_watches_fr945", "2022-12-25", "fr945_lte"),
)

EMPTY_LINE = (
    "No daily resting HR rows: they come from `runcoach import` of the Garmin export and from `runcoach sync`."
)

# The hand-built files: a made-up watch, its made-up days and figures.
BUILT_SERIAL = 7654321
BUILT_PRODUCT = 2431
BUILT_WATCH = "fr235"
BUILT_OFFSET = timedelta(seconds=-18000)
BUILT_FIRST_DAY = date(2031, 5, 1)


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Refuse every socket connection to an address off the loopback."""
    seen: list[Any] = []
    real_connect = socket.socket.connect
    loopback = {"127.0.0.1", "::1", "localhost"}

    def connect(self: socket.socket, address: Any) -> Any:
        host = address[0] if isinstance(address, tuple) else address
        if host not in loopback:
            seen.append(address)
            raise OSError(f"network blocked in tests: {address!r}")
        return real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", connect)
    return seen


def _line(day: str, watch: str, bpm: int, avg: int | None, not_final: bool = False) -> str:
    """One row line in the command's layout: the watch padded to 11, each figure right-aligned in 3."""
    shown = "-" if avg is None else str(avg)
    line = f"{day}  {watch:<11}  day {bpm:>3}  7-day {shown:>3}"
    return line + ("  not final" if not_final else "")


def _post(client, data: bytes, what: str) -> None:
    response = client.post("/sessions", files={"file": ("upload.fit", data)})
    assert response.status_code == 200, (what, response.status_code)
    assert response.json()["resting_hr"] is True, what


def _built_days(count: int) -> list[date]:
    return [BUILT_FIRST_DAY + timedelta(days=offset) for offset in range(count)]


def _built_figures(index: int) -> tuple[int, int]:
    """The made-up (day figure, 7-day average) of the ``index``-th built day: no two days alike."""
    return 40 + index, 45 + index


def _built_file(day: date, index: int) -> bytes:
    """One settled reading of the made-up watch for ``day``: written at the next local midnight."""
    bpm, avg = _built_figures(index)
    # The watch's wall-clock times, labelled UTC as the decoder returns a ``local_timestamp``.
    local_noon = datetime.combine(day, time(12), tzinfo=UTC)
    local_midnight_after = datetime.combine(day + timedelta(days=1), time(0), tzinfo=UTC)
    return built.monitoring_file(
        BUILT_SERIAL,
        BUILT_PRODUCT,
        local_midnight_after - BUILT_OFFSET + timedelta(hours=1),
        [
            built.MonitoringInfo(local_noon - BUILT_OFFSET, local_noon),
            built.Reading(local_midnight_after - BUILT_OFFSET, bpm, avg),
        ],
    )


def _served(client, **params: str) -> list[dict[str, Any]]:
    response = client.get(PATH, params=params)
    assert response.status_code == 200, response.status_code
    return response.json()["rows"]


def test_the_ac10_listing_against_the_app(cli_against_app) -> None:
    client = cli_against_app
    pinned = {}
    for fixture, day, watch in AC10_POSTED:
        (reading,) = rule_pins.EXPECTED[fixture]
        # The pinned reading is the one AC10 names: its day and watch are the typed ones.
        assert (reading.day.isoformat(), reading.watch, reading.watch_serial) == (day, watch, SERIAL[watch])
        pinned[day, watch] = reading
        _post(client, (MONITORING / f"{fixture}.fit").read_bytes(), fixture)

    result = _run("resting-hr", "--since", "2022-12-25", "--until", "2023-01-02")

    assert result.exit_code == 0
    lines = result.output.splitlines()
    assert len(lines) == 6, len(lines)
    # Served order: by day, then by serial; which watch has the smaller serial is the table's word.
    watches = sorted(SERIAL, key=SERIAL.get)  # type: ignore[arg-type]
    order = [(day, watch) for day in ("2022-12-25", "2023-01-02") for watch in watches]
    assert [(row["day"], row["watch"]) for row in _served(client)] == order
    expected = [
        _line(
            day,
            watch,
            pinned[day, watch].garmin_day_bpm,
            pinned[day, watch].garmin_7day_avg_bpm,
            not_final=pinned[day, watch].state == "not_final",
        )
        for day, watch in order
    ]
    # Compared line by line, so a failure names the line and prints no reading.
    assert [got == want for got, want in zip(lines[:4], expected, strict=True)] == [True] * 4
    # ``not final`` is on the ``fr235`` line of 2023-01-02 and on no other.
    marked = [line for line in lines[:4] if line.endswith("  not final")]
    assert len(marked) == 1 and marked[0].startswith("2023-01-02  fr235 ")
    assert sum("not final" in line for line in lines[:4]) == 1
    assert not any("Showing" in line for line in lines)
    assert lines[4:] == ["Rows: 4 (3 settled, 1 not final)", "Not final: 2023-01-02"]


def test_31_days_against_the_app(cli_against_app) -> None:
    client = cli_against_app
    days = _built_days(31)
    # Posted newest first: the listing's order is the store's, not the upload order.
    for index in reversed(range(31)):
        _post(client, _built_file(days[index], index), days[index].isoformat())
    served = _served(client)
    assert [row["day"] for row in served] == [day.isoformat() for day in days]
    assert {(row["watch"], row["state"]) for row in served} == {(BUILT_WATCH, "settled")}
    every = [_line(day.isoformat(), BUILT_WATCH, *_built_figures(index)) for index, day in enumerate(days)]

    result = _run("resting-hr")

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[0] == "Showing the newest 30 of 31 days"
    assert lines[1:-1] == every[1:]
    assert len(lines[1:-1]) == 30
    assert not any(line.startswith(days[0].isoformat()) for line in lines)
    assert lines[-1] == "Rows: 31 (31 settled, 0 not final)"

    # The same store with an option: every row, the oldest day among them, and no ``Showing`` line.
    since_oldest = _run("resting-hr", "--since", days[0].isoformat())

    assert since_oldest.exit_code == 0, since_oldest.output
    assert since_oldest.output.splitlines() == [*every, "Rows: 31 (31 settled, 0 not final)"]

    # ``--until`` is the API's bound: the rows up to that day, counted by the footer as that call's.
    until_third = _run("resting-hr", "--until", days[2].isoformat())

    assert until_third.exit_code == 0, until_third.output
    assert until_third.output.splitlines() == [*every[:3], "Rows: 3 (3 settled, 0 not final)"]


def test_an_empty_table_against_the_app(cli_against_app) -> None:
    client = cli_against_app
    assert _served(client) == []

    result = _run("resting-hr")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [EMPTY_LINE]

    # A range that holds no row prints the same line, on a store that has a row outside it.
    (day,) = _built_days(1)
    _post(client, _built_file(day, 0), day.isoformat())
    assert len(_served(client)) == 1
    before = (day - timedelta(days=1)).isoformat()

    in_an_empty_range = _run("resting-hr", "--until", before)

    assert in_an_empty_range.exit_code == 0, in_an_empty_range.output
    assert in_an_empty_range.output.splitlines() == [EMPTY_LINE]
    assert _run("resting-hr").output.splitlines()[-1] == "Rows: 1 (1 settled, 0 not final)"


@pytest.mark.parametrize(
    ("args", "param", "words"),
    [
        pytest.param(["--since", "2031-5-1"], "since", "'2031-5-1' is not a YYYY-MM-DD date", id="since-not-padded"),
        pytest.param(["--until", "tomorrow"], "until", "'tomorrow' is not a YYYY-MM-DD date", id="until-a-word"),
        pytest.param(["--since", ""], "since", "is not a YYYY-MM-DD date", id="since-empty"),
        pytest.param(
            ["--since", "2031-05-02", "--until", "2031-05-01"],
            "since",
            "since 2031-05-02 is after until 2031-05-01",
            id="since-after-until",
        ),
    ],
)
def test_a_refused_date_against_the_app(cli_against_app, args: list[str], param: str, words: str) -> None:
    client = cli_against_app
    (day,) = _built_days(1)
    _post(client, _built_file(day, 0), day.isoformat())
    # What the API itself answers to the same values.
    refused = client.get(PATH, params=dict(zip(*[iter(a.lstrip("-") for a in args)] * 2, strict=True)))
    assert refused.status_code == 422, refused.status_code
    (item,) = refused.json()["detail"]
    assert item["loc"] == ["query", param]
    assert words in item["msg"]

    result = _run("resting-hr", *args)

    assert result.exit_code == 1, result.output
    assert result.output.strip() == f"Error: API returned 422: query.{param}: {item['msg']}"
    # The one line is the error: no row line of the stored day and no footer beside it.
    assert len(result.output.splitlines()) == 1 and "Rows:" not in result.output
