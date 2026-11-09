"""Tests for ``runcoach episodes add|list|edit|delete`` (F035 AC9, against a mocked API).

The API is an ``httpx.MockTransport`` serving bodies shaped as the served ``/episodes`` routes:
``POST`` answers 201 with the stored ``Episode``, ``GET /episodes`` the list, ``GET`` and ``PUT``
``/episodes/{id}`` the episode, ``DELETE`` 204, an unknown id 404 with ``episode {id} not found``,
and a refused body 422 with FastAPI's ``detail`` list.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from runcoach_cli.main import app
from typer.testing import CliRunner

runner = CliRunner()

pytestmark = pytest.mark.usefixtures("prewritten_config")

INPUT_FIELDS = {
    "first_day",
    "rebuild_start",
    "back_to_normal",
    "cause",
    "body_site",
    "onset",
    "dates_from",
    "note",
}


def _episode(**changes: Any) -> dict[str, Any]:
    body = {
        "episode_id": 3,
        "first_day": "2021-09-18",
        "rebuild_start": "2021-11-06",
        "back_to_normal": None,
        "cause": "load_injury",
        "body_site": "calf_achilles",
        "onset": "stopped",
        "dates_from": "notes",
        "note": "calf",
        "created_at": "2026-11-08T12:00:00Z",
        "updated_at": "2026-11-08T12:00:00Z",
    }
    body.update(changes)
    return body


class _Recorder:
    def __init__(self, respond: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[httpx.Request] = []
        self._respond = respond

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._respond(request)


@pytest.fixture
def serve(install_mock_client) -> Callable[[Callable[[httpx.Request], httpx.Response]], _Recorder]:
    def _serve(respond: Callable[[httpx.Request], httpx.Response]) -> _Recorder:
        recorder = _Recorder(respond)
        install_mock_client(recorder)
        return recorder

    return _serve


def _stored_episode_api(stored: dict[str, Any]) -> Callable[[httpx.Request], httpx.Response]:
    """GET answers ``stored``; PUT answers ``stored`` with the put body's fields."""

    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=stored)
        if request.method == "PUT":
            sent = json.loads(request.content)
            served = dict(stored)
            served.update({k: v for k, v in sent.items()})
            if served["note"] is None:
                served["note"] = ""
            return httpx.Response(200, json=served)
        return httpx.Response(405)

    return respond


AC9_ADD = [
    "episodes",
    "add",
    "--first-day",
    "2021-09-18",
    "--rebuild-start",
    "2021-11-06",
    "--cause",
    "load_injury",
    "--site",
    "calf_achilles",
    "--onset",
    "stopped",
    "--dates-from",
    "notes",
    "--note",
    "calf",
]


def test_add_with_every_option_prints_the_stored_episode(serve) -> None:
    api = serve(lambda request: httpx.Response(201, json=_episode()))

    result = runner.invoke(app, AC9_ADD)

    assert result.exit_code == 0, result.output
    [request] = api.requests
    assert request.method == "POST"
    assert request.url == "http://example.test/episodes"
    assert json.loads(request.content) == {
        "first_day": "2021-09-18",
        "rebuild_start": "2021-11-06",
        "cause": "load_injury",
        "body_site": "calf_achilles",
        "onset": "stopped",
        "dates_from": "notes",
        "note": "calf",
    }
    assert result.output.strip() == (
        "Added episode 3: 2021-09-18 to open; rebuild 2021-11-06; load_injury; site calf_achilles; "
        'onset stopped; dates from notes; note "calf"'
    )


def test_add_with_only_the_required_options_sends_only_them(serve) -> None:
    served = _episode(rebuild_start=None, body_site=None, onset=None, dates_from=None, note="", cause="illness")
    api = serve(lambda request: httpx.Response(201, json=served))

    result = runner.invoke(app, ["episodes", "add", "--first-day", "2025-10-20", "--cause", "illness"])

    assert result.exit_code == 0, result.output
    [request] = api.requests
    assert json.loads(request.content) == {"first_day": "2025-10-20", "cause": "illness"}
    assert "rebuild none; illness; site none; onset none; dates from none; note none" in result.output


def test_add_needs_a_first_day_and_a_cause(serve) -> None:
    api = serve(lambda request: httpx.Response(201, json=_episode()))

    assert runner.invoke(app, ["episodes", "add", "--cause", "illness"]).exit_code == 2
    assert runner.invoke(app, ["episodes", "add", "--first-day", "2025-10-20"]).exit_code == 2
    assert api.requests == []


def test_list_shows_an_empty_back_to_normal_as_open(serve) -> None:
    episodes = [
        _episode(episode_id=1, first_day="2019-09-21", rebuild_start=None, back_to_normal="2019-10-30", note=""),
        _episode(),
    ]
    api = serve(lambda request: httpx.Response(200, json={"episodes": episodes}))

    result = runner.invoke(app, ["episodes", "list"])

    assert result.exit_code == 0, result.output
    [request] = api.requests
    assert request.method == "GET"
    assert request.url == "http://example.test/episodes"
    assert result.output.splitlines() == [
        ("1: 2019-09-21 to 2019-10-30; rebuild none; load_injury; site calf_achilles; onset stopped; "
        "dates from notes; note none"),
        ("3: 2021-09-18 to open; rebuild 2021-11-06; load_injury; site calf_achilles; onset stopped; "
        'dates from notes; note "calf"'),
    ]


def test_list_says_when_there_are_none(serve) -> None:
    serve(lambda request: httpx.Response(200, json={"episodes": []}))

    result = runner.invoke(app, ["episodes", "list"])

    assert result.exit_code == 0, result.output
    assert result.output.strip() == "No episodes."


def test_edit_changes_only_the_options_given(serve) -> None:
    api = serve(_stored_episode_api(_episode()))

    result = runner.invoke(app, ["episodes", "edit", "3", "--back-to-normal", "2021-12-19", "--cause", "existing_condition"])

    assert result.exit_code == 0, result.output
    get, put = api.requests
    assert (get.method, str(get.url)) == ("GET", "http://example.test/episodes/3")
    assert (put.method, str(put.url)) == ("PUT", "http://example.test/episodes/3")
    assert json.loads(put.content) == {
        "first_day": "2021-09-18",
        "rebuild_start": "2021-11-06",
        "back_to_normal": "2021-12-19",
        "cause": "existing_condition",
        "body_site": "calf_achilles",
        "onset": "stopped",
        "dates_from": "notes",
        "note": "calf",
    }
    assert result.output.splitlines() == [
        "Updated episode 3: back_to_normal open -> 2021-12-19; cause load_injury -> existing_condition",
        ("3: 2021-09-18 to 2021-12-19; rebuild 2021-11-06; existing_condition; site calf_achilles; "
        'onset stopped; dates from notes; note "calf"'),
    ]


def test_edit_puts_only_the_eight_input_fields(serve) -> None:
    api = serve(_stored_episode_api(_episode()))

    result = runner.invoke(app, ["episodes", "edit", "3", "--note", "calf, left"])

    assert result.exit_code == 0, result.output
    put = api.requests[1]
    sent = json.loads(put.content)
    assert set(sent) == INPUT_FIELDS
    assert "episode_id" not in sent and "created_at" not in sent and "updated_at" not in sent
    assert sent["note"] == "calf, left"


CLEARS = [
    pytest.param("--clear-rebuild-start", "rebuild_start", "--rebuild-start", "2021-11-07", id="rebuild-start"),
    pytest.param("--clear-back-to-normal", "back_to_normal", "--back-to-normal", "2021-12-19", id="back-to-normal"),
    pytest.param("--clear-site", "body_site", "--site", "knee", id="site"),
    pytest.param("--clear-onset", "onset", "--onset", "cut_back", id="onset"),
    pytest.param("--clear-dates-from", "dates_from", "--dates-from", "memory", id="dates-from"),
    pytest.param("--clear-note", "note", "--note", "other", id="note"),
]


@pytest.mark.parametrize(("clear_flag", "field", "value_flag", "value"), CLEARS)
def test_each_clear_flag_clears_its_field(serve, clear_flag: str, field: str, value_flag: str, value: str) -> None:
    stored = _episode(back_to_normal="2021-12-19")
    api = serve(_stored_episode_api(stored))

    result = runner.invoke(app, ["episodes", "edit", "3", clear_flag])

    assert result.exit_code == 0, result.output
    sent = json.loads(api.requests[1].content)
    assert sent[field] is None
    expected = {name: stored[name] for name in INPUT_FIELDS}
    expected[field] = None
    assert sent == expected
    assert result.output.splitlines()[0].startswith(f"Updated episode 3: {field} ")


@pytest.mark.parametrize(("clear_flag", "field", "value_flag", "value"), CLEARS)
def test_a_value_with_its_own_clear_flag_is_refused_before_any_call(
    serve, clear_flag: str, field: str, value_flag: str, value: str
) -> None:
    api = serve(_stored_episode_api(_episode()))

    result = runner.invoke(app, ["episodes", "edit", "3", value_flag, value, clear_flag])

    assert result.exit_code != 0, result.output
    assert api.requests == []
    assert "Updated" not in result.output


def test_a_value_with_another_fields_clear_flag_is_accepted(serve) -> None:
    api = serve(_stored_episode_api(_episode()))

    result = runner.invoke(app, ["episodes", "edit", "3", "--site", "knee", "--clear-note"])

    assert result.exit_code == 0, result.output
    sent = json.loads(api.requests[1].content)
    assert (sent["body_site"], sent["note"]) == ("knee", None)


def test_edit_with_no_option_is_refused_before_any_call(serve) -> None:
    api = serve(_stored_episode_api(_episode()))

    result = runner.invoke(app, ["episodes", "edit", "3"])

    assert result.exit_code == 2, result.output
    assert api.requests == []


def test_edit_of_an_unknown_id_prints_the_404_and_puts_nothing(serve) -> None:
    api = serve(lambda request: httpx.Response(404, json={"detail": "episode 9 not found"}))

    result = runner.invoke(app, ["episodes", "edit", "9", "--cause", "illness"])

    assert result.exit_code == 1, result.output
    assert "API returned 404: episode 9 not found" in result.output
    assert [r.method for r in api.requests] == ["GET"]


def test_delete_prints_what_was_removed(serve) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json=_episode())
        return httpx.Response(204)

    api = serve(respond)

    result = runner.invoke(app, ["episodes", "delete", "3"])

    assert result.exit_code == 0, result.output
    assert [(r.method, str(r.url)) for r in api.requests] == [
        ("GET", "http://example.test/episodes/3"),
        ("DELETE", "http://example.test/episodes/3"),
    ]
    assert result.output.strip() == (
        "Removed episode 3: 2021-09-18 to open; rebuild 2021-11-06; load_injury; site calf_achilles; "
        'onset stopped; dates from notes; note "calf"'
    )


def test_delete_of_an_unknown_id_prints_the_404(serve) -> None:
    api = serve(lambda request: httpx.Response(404, json={"detail": "episode 9 not found"}))

    result = runner.invoke(app, ["episodes", "delete", "9"])

    assert result.exit_code == 1, result.output
    assert "API returned 404: episode 9 not found" in result.output
    assert "Removed" not in result.output
    assert [r.method for r in api.requests] == ["GET"]


def test_a_refused_input_prints_the_api_reason_and_exits_non_zero(serve) -> None:
    detail = [
        {
            "type": "value_error",
            "loc": ["body", "first_day"],
            "msg": "Value error, first_day 2026-11-09 is after today (2026-11-08) in the athlete's timezone",
            "input": "2026-11-09",
        }
    ]
    serve(lambda request: httpx.Response(422, json={"detail": detail}))

    result = runner.invoke(app, ["episodes", "add", "--first-day", "2026-11-09", "--cause", "illness"])

    assert result.exit_code == 1, result.output
    assert "API returned 422" in result.output
    assert "body.first_day: Value error, first_day 2026-11-09 is after today" in result.output
    assert "Added" not in result.output


def test_an_unreachable_api_exits_1(serve) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    serve(refuse)

    result = runner.invoke(app, ["episodes", "list"])

    assert result.exit_code == 1, result.output
    assert "could not reach API at http://example.test" in result.output


def test_a_malformed_episode_body_is_reported_not_raised(serve) -> None:
    serve(lambda request: httpx.Response(201, json={"episode_id": 3}))

    result = runner.invoke(app, ["episodes", "add", "--first-day", "2025-10-20", "--cause", "illness"])

    assert result.exit_code == 1, result.output
    assert "could not be understood" in result.output
