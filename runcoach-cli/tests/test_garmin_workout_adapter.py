"""The real Garmin adapter's workout calls (``GarminConnectClient``) through the installed library.

Every test drives the library's real ``Garmin`` with only its HTTP session stubbed
(``library_garmin``), so the method and URL each call sends are the library's own and are asserted
from what the stub session saw. Behind that, ``credential_login_network`` blocks ``requests`` and
every ``curl_cffi`` entry point (the library posts through ``curl_cffi``, which bypasses ``requests``
stubs); each test asserts that backstop saw nothing, so no call can reach the athlete's account.

Library facts these tests rely on (read from the installed 0.3.17 source): the write calls go
through ``Client.post`` / ``Client.delete`` with no error decorator, so a 5xx arrives as
``GarminConnectConnectionError("API Error 502")`` and a network failure as the raw ``requests``
error; ``get_scheduled_workouts`` sends the month 0-indexed; ``update_workout`` sends PUT with
``workoutId`` in the body forced to the id.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
import requests

from runcoach_cli import garmin, garmin_connect

WORKOUT_ID = 1796491258
SCHEDULE_ID = 1500123456
BODY = {"workoutName": "runcoach Tempo 20:00", "sportType": {"sportTypeId": 1, "sportTypeKey": "running"}}


@pytest.fixture
def blocked(library_garmin, credential_login_network):
    """``make(answer)`` -> ``(client, session, stray, sent_json)``; ``stray`` lists any URL that got
    past the stub session to ``requests`` or ``curl_cffi`` (it must stay empty)."""
    stray = credential_login_network(requests.ConnectionError("blocked in tests"))

    def make(answer: Any):
        reply = answer if callable(answer) else (lambda method, url, params: answer)
        lib, session = library_garmin(reply)
        sent_json: list[Any] = []
        record = session.request

        def request(method: str, url: str, **kwargs: Any):
            sent_json.append(kwargs.get("json"))
            return record(method, url, **kwargs)

        session.request = request  # type: ignore[method-assign]
        return garmin_connect.GarminConnectClient(lib), session, stray, sent_json

    return make


def _only(session, stray) -> tuple[str, str]:
    assert stray == []
    assert len(session.requests) == 1, session.requests
    method, url = session.requests[0]
    return method, url


def test_upload_workout_posts_through_the_block(blocked) -> None:
    # AC-12: the write goes only to the stub session; nothing reaches requests or curl_cffi.
    client, session, stray, sent_json = blocked({"workoutId": WORKOUT_ID, **BODY})
    created = client.upload_workout(BODY)
    method, url = _only(session, stray)
    assert method == "POST"
    assert url.endswith("/workout-service/workout")
    assert sent_json == [BODY]
    assert created["workoutId"] == WORKOUT_ID


def test_get_workout_reads_by_id(blocked) -> None:
    client, session, stray, _ = blocked({"workoutId": WORKOUT_ID, **BODY})
    assert client.get_workout(WORKOUT_ID)["workoutId"] == WORKOUT_ID
    method, url = _only(session, stray)
    assert (method, url.split("?")[0].endswith(f"/workout-service/workout/{WORKOUT_ID}")) == ("GET", True)


def test_list_workouts_pages(blocked) -> None:
    seen_params: list[dict] = []

    def answer(method, url, params):
        seen_params.append(params)
        return [{"workoutId": WORKOUT_ID, "workoutName": "runcoach Tempo 20:00"}]

    client, session, stray, _ = blocked(answer)
    assert client.list_workouts(100, 50) == [{"workoutId": WORKOUT_ID, "workoutName": "runcoach Tempo 20:00"}]
    method, url = _only(session, stray)
    assert method == "GET"
    assert url.endswith("/workout-service/workouts")
    assert seen_params == [{"start": 100, "limit": 50}]


def test_schedule_workout_posts_the_day(blocked) -> None:
    client, session, stray, sent_json = blocked({"workoutScheduleId": SCHEDULE_ID})
    assert client.schedule_workout(WORKOUT_ID, date(2026, 12, 19)) == {"workoutScheduleId": SCHEDULE_ID}
    method, url = _only(session, stray)
    assert method == "POST"
    assert url.endswith(f"/workout-service/schedule/{WORKOUT_ID}")
    assert sent_json == [{"date": "2026-12-19"}]


def test_scheduled_reads_the_month(blocked) -> None:
    items = [{"id": SCHEDULE_ID, "itemType": "workout", "workoutId": WORKOUT_ID, "date": "2026-12-19"}]
    client, session, stray, _ = blocked({"startDayOfMonth": "2026-11-30", "calendarItems": items})
    assert client.scheduled(2026, 12) == items
    method, url = _only(session, stray)
    assert method == "GET"
    # December is month 11 on the wire (the library shifts the 1-12 month).
    assert url.endswith("/calendar-service/year/2026/month/11")

    empty, session2, stray2, _ = blocked({"startDayOfMonth": "2026-11-30"})
    assert empty.scheduled(2026, 12) == []
    _only(session2, stray2)


def test_unschedule_deletes_the_schedule(blocked) -> None:
    client, session, stray, _ = blocked({})
    assert client.unschedule(SCHEDULE_ID) is None
    method, url = _only(session, stray)
    assert method == "DELETE"
    assert url.endswith(f"/workout-service/schedule/{SCHEDULE_ID}")


def test_delete_workout_deletes_the_template(blocked) -> None:
    client, session, stray, _ = blocked({})
    assert client.delete_workout(WORKOUT_ID) is None
    method, url = _only(session, stray)
    assert method == "DELETE"
    assert url.endswith(f"/workout-service/workout/{WORKOUT_ID}")


def test_update_workout_puts_through_the_block(blocked) -> None:
    """The library replaces the workout with PUT to its URL and forces ``workoutId`` in the body to
    the id, so a body read without its id still updates that workout."""
    client, session, stray, sent_json = blocked({})
    assert client.update_workout(WORKOUT_ID, BODY) is None
    method, url = _only(session, stray)
    assert method == "PUT"
    assert url.endswith(f"/workout-service/workout/{WORKOUT_ID}")
    assert sent_json == [{**BODY, "workoutId": WORKOUT_ID}]


def test_upload_5xx_is_a_garmin_error_with_its_status(blocked) -> None:
    # AC-8: what the send command really gets for a 5xx and for a timeout on the upload.
    client, session, stray, _ = blocked(502)
    with pytest.raises(garmin.GarminError) as info:
        client.upload_workout(BODY)
    assert type(info.value) is garmin.GarminError
    assert info.value.status == 502
    assert _only(session, stray)[0] == "POST"

    # AC-13: a raw network error from a write call (no library wrapper) is unreachable, no status.
    client, session, stray, _ = blocked(requests.Timeout("Read timed out. (read timeout=15)"))
    with pytest.raises(garmin.GarminUnreachable) as info:
        client.upload_workout(BODY)
    assert info.value.status is None
    assert _only(session, stray)[0] == "POST"

    client, session, stray, _ = blocked(requests.ConnectionError("connection refused"))
    with pytest.raises(garmin.GarminUnreachable):
        client.upload_workout(BODY)
    _only(session, stray)
