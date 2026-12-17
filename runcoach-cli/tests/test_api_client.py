"""Tests for the httpx GET /health wrapper.

Network failures (connect error / timeout) are simulated via httpx.MockTransport
handlers that raise directly - never by pointing at a genuinely slow or
unreachable endpoint. This keeps the suite fast and deterministic while still
proving get_health() converts the underlying httpx exceptions correctly.
"""

import json
import time

import httpx
import pytest

from runcoach_cli import api_client


def test_get_health_returns_response_and_raises_on_unreachable(install_mock_client) -> None:
    # 1. Server responds 200 with a well-formed body -> returned unchanged.
    def ok_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/health"
        return httpx.Response(200, json={"status": "ok", "version": "0.1.0"})

    install_mock_client(ok_handler)
    response = api_client.get_health("http://example.test")
    assert isinstance(response, httpx.Response)
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": "0.1.0"}

    # 2. Connection refused / no listener -> ApiUnreachableError naming base_url.
    def connect_error_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    install_mock_client(connect_error_handler)
    with pytest.raises(api_client.ApiUnreachableError) as exc_info:
        api_client.get_health("http://example.test")
    assert exc_info.value.base_url == "http://example.test"
    assert "http://example.test" in str(exc_info.value)

    # 3. Simulated timeout -> ApiUnreachableError, raised immediately (bounded,
    #    not an indefinite hang) - the mock handler raises directly so no real
    #    5s wait ever elapses.
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("timed out", request=request)

    install_mock_client(timeout_handler)
    started = time.monotonic()
    with pytest.raises(api_client.ApiUnreachableError) as exc_info:
        api_client.get_health("http://example.test")
    elapsed = time.monotonic() - started
    assert exc_info.value.base_url == "http://example.test"
    assert elapsed < 1.0  # must not actually block near the 5s timeout


def test_get_health_uses_bounded_five_second_timeout() -> None:
    # The module-level client applies a single bare-float timeout uniformly
    # to connect/read/write/pool, per the "bounded 5s total" requirement -
    # not a per-phase httpx.Timeout(...) object that could total up to 20s.
    timeout = api_client.client.timeout
    assert timeout.connect == 5.0
    assert timeout.read == 5.0
    assert timeout.write == 5.0
    assert timeout.pool == 5.0


def test_get_health_translates_other_transport_errors(install_mock_client) -> None:
    # A transport-layer failure other than connect/timeout (e.g. the API
    # process crashes mid-response) must also become ApiUnreachableError,
    # not propagate as a raw httpx.TransportError subclass.
    def read_error_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadError("boom", request=request)

    install_mock_client(read_error_handler)
    with pytest.raises(api_client.ApiUnreachableError) as exc_info:
        api_client.get_health("http://example.test")
    assert exc_info.value.base_url == "http://example.test"


def test_get_health_does_not_swallow_non_2xx_response(install_mock_client) -> None:
    # Non-2xx responses are returned unchanged, not translated into
    # ApiUnreachableError - status-code handling is the caller's job (T010).
    def error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"detail": "boom"})

    install_mock_client(error_handler)
    response = api_client.get_health("http://example.test")
    assert response.status_code == 500
    assert response.json() == {"detail": "boom"}


def test_upload_fit_posts_multipart_to_sessions_and_returns_response(tmp_path, install_mock_client) -> None:
    # A well-formed 201 response is returned unchanged; the file is sent as
    # multipart form data under the "file" field, named after the path.
    fit_path = tmp_path / "activity.fit"
    fit_path.write_bytes(b"binary-fit-content")

    def created_handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/sessions"
        assert request.method == "POST"
        assert b'name="file"' in request.content
        assert b"activity.fit" in request.content
        assert b"binary-fit-content" in request.content
        return httpx.Response(201, json={"session_id": "abc-123", "quality_flags": []})

    install_mock_client(created_handler)
    response = api_client.upload_fit("http://example.test", fit_path)
    assert isinstance(response, httpx.Response)
    assert response.status_code == 201
    assert response.json() == {"session_id": "abc-123", "quality_flags": []}


def test_upload_fit_raises_api_unreachable_on_connect_error(tmp_path, install_mock_client) -> None:
    fit_path = tmp_path / "activity.fit"
    fit_path.write_bytes(b"binary-fit-content")

    def connect_error_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    install_mock_client(connect_error_handler)
    with pytest.raises(api_client.ApiUnreachableError) as exc_info:
        api_client.upload_fit("http://example.test", fit_path)
    assert exc_info.value.base_url == "http://example.test"


def test_upload_fit_uses_longer_timeout_than_health_check(tmp_path, install_mock_client) -> None:
    # FIT uploads can be up to 50MB (the API's own cap); the 5s timeout tuned
    # for the tiny /health payload is nowhere near enough for a large
    # multipart upload on a slow connection. upload_fit must use a longer,
    # upload-appropriate timeout on its POST call - not silently inherit the
    # health-check client's 5.0s default. We capture the timeout actually
    # threaded through to the transport (httpx resolves it into
    # request.extensions["timeout"] before the transport ever sees the
    # request) rather than just asserting "no exception raised", since a 5s
    # timeout never actually elapses against a fast local MockTransport.
    fit_path = tmp_path / "activity.fit"
    fit_path.write_bytes(b"binary-fit-content")

    captured_timeouts: list[dict] = []

    def created_handler(request: httpx.Request) -> httpx.Response:
        captured_timeouts.append(request.extensions["timeout"])
        return httpx.Response(201, json={"session_id": "abc-123", "quality_flags": []})

    install_mock_client(created_handler)
    api_client.upload_fit("http://example.test", fit_path)

    assert len(captured_timeouts) == 1
    upload_timeout = captured_timeouts[0]
    assert upload_timeout["read"] > 5.0
    assert upload_timeout["write"] > 5.0


def test_upload_fit_does_not_swallow_non_2xx_response(tmp_path, install_mock_client) -> None:
    fit_path = tmp_path / "activity.fit"
    fit_path.write_bytes(b"binary-fit-content")

    def error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, text="invalid FIT file")

    install_mock_client(error_handler)
    response = api_client.upload_fit("http://example.test", fit_path)
    assert response.status_code == 400
    assert response.text == "invalid FIT file"


# ---------------------------------------------------------------------------
# T063 -- the upload-time resting-capture override
# ---------------------------------------------------------------------------


def _capture_request_content(install_mock_client) -> list[bytes]:
    captured: list[bytes] = []

    def created_handler(request: httpx.Request) -> httpx.Response:
        captured.append(request.content)
        return httpx.Response(201, json={"session_id": "abc-123", "quality_flags": []})

    install_mock_client(created_handler)
    return captured


def test_upload_fit_sends_the_resting_capture_flag_alongside_the_file(
    tmp_path, install_mock_client
) -> None:
    # F004's upload-time override: the athlete declaring *this file* a resting
    # capture, for a file recorded on a profile the config does not name. It
    # rides in the same multipart body as the file, as a form field the API
    # reads with ``Form(...)``.
    fit_path = tmp_path / "activity.fit"
    fit_path.write_bytes(b"binary-fit-content")
    captured = _capture_request_content(install_mock_client)

    api_client.upload_fit("http://example.test", fit_path, resting_capture=True)

    assert b'name="resting_capture"' in captured[0]
    assert b"true" in captured[0]
    # The file part is not displaced by the new one.
    assert b'name="file"' in captured[0]
    assert b"binary-fit-content" in captured[0]


def test_upload_fit_spells_out_false_rather_than_sending_a_blank_part(
    tmp_path, install_mock_client
) -> None:
    # An *empty* form value is not a bool pydantic accepts -- verified against
    # the installed pydantic's ``TypeAdapter(bool)``, which raises on "" -- so
    # the client must never send a blank part. Spelling "false" out keeps one
    # wire shape for both answers instead of two.
    fit_path = tmp_path / "activity.fit"
    fit_path.write_bytes(b"binary-fit-content")
    captured = _capture_request_content(install_mock_client)

    api_client.upload_fit("http://example.test", fit_path)

    assert b'name="resting_capture"' in captured[0]
    assert b"false" in captured[0]


# ---------------------------------------------------------------------------
# F019 -- GET /sessions, the list call
# ---------------------------------------------------------------------------


def test_list_sessions_gets_sessions_with_limit_and_since_and_a_30_second_timeout(
    install_mock_client,
) -> None:
    # A 50-row page of long runs took about 4 s and a 200-row page about 15 s before the
    # records index, against the shared client's 5 s default; the list call carries its own
    # 30 s timeout, captured where httpx resolves it (request.extensions["timeout"]).
    captured: list[httpx.Request] = []

    def page_handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"items": [], "next_cursor": None})

    install_mock_client(page_handler)

    first = api_client.list_sessions("http://example.test", since=None, limit=200)
    second = api_client.list_sessions("http://example.test", since="abc=", limit=50)

    assert first.status_code == 200 and second.status_code == 200
    assert [r.method for r in captured] == ["GET", "GET"]
    assert [r.url.path for r in captured] == ["/sessions", "/sessions"]
    assert captured[0].url.params["limit"] == "200"
    assert "since" not in captured[0].url.params
    assert captured[1].url.params["limit"] == "50"
    assert captured[1].url.params["since"] == "abc="
    for request in captured:
        timeout = request.extensions["timeout"]
        assert timeout["connect"] == 30.0
        assert timeout["read"] == 30.0
        assert timeout["write"] == 30.0
        assert timeout["pool"] == 30.0
    assert api_client.LIST_TIMEOUT == 30.0


def test_list_sessions_raises_api_unreachable_on_transport_errors(install_mock_client) -> None:
    def read_error_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadError("boom", request=request)

    install_mock_client(read_error_handler)
    with pytest.raises(api_client.ApiUnreachableError) as exc_info:
        api_client.list_sessions("http://example.test", since=None, limit=50)
    assert exc_info.value.base_url == "http://example.test"


def test_list_sessions_does_not_swallow_non_2xx_response(install_mock_client) -> None:
    def error_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"detail": [{"loc": ["query", "since"]}]})

    install_mock_client(error_handler)
    response = api_client.list_sessions("http://example.test", since="bad", limit=50)
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["query", "since"]


def test_list_sessions_sends_include_nights_only_when_asked(install_mock_client) -> None:
    # A call that does not ask for nights sends exactly the parameters it always has, in the same
    # order (the sync's range walk relies on that); include_nights=true is added only when asked,
    # and an explicit False is the same as leaving it out.
    captured: list[httpx.Request] = []

    def page_handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"items": [], "next_cursor": None})

    install_mock_client(page_handler)

    api_client.list_sessions("http://example.test", since=None, limit=200)
    api_client.list_sessions("http://example.test", since="abc=", limit=50)
    api_client.list_sessions("http://example.test", since="abc=", limit=50, include_nights=False)
    api_client.list_sessions("http://example.test", since=None, limit=200, include_nights=True)
    api_client.list_sessions("http://example.test", since="abc=", limit=50, include_nights=True)

    queries = [request.url.query for request in captured]
    assert queries == [
        b"limit=200",
        b"limit=50&since=abc%3D",
        b"limit=50&since=abc%3D",
        b"limit=200&include_nights=true",
        b"limit=50&since=abc%3D&include_nights=true",
    ]


# ---------------------------------------------------------------------------
# F025 -- PUT /sessions/{id}/laps and POST /laps/candidates
# ---------------------------------------------------------------------------


def _timeouts(request: httpx.Request) -> set[float]:
    return set(request.extensions["timeout"].values())


def test_put_session_laps_sends_the_file_as_multipart_with_the_upload_timeout(install_mock_client) -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        request.read()
        captured.append(request)
        return httpx.Response(200, json={"session_id": "s1", "laps": 3, "workout_steps": 0})

    install_mock_client(handler)

    response = api_client.put_session_laps("http://example.test", "abc123", b"FITBYTES")

    assert response.status_code == 200
    (request,) = captured
    assert request.method == "PUT"
    assert request.url.path == "/sessions/abc123/laps"
    assert request.headers["content-type"].startswith("multipart/form-data")
    body = request.content
    assert b'name="file"' in body and b"FITBYTES" in body
    assert b'filename="garmin-' in body
    assert _timeouts(request) == {api_client.UPLOAD_TIMEOUT}


def test_put_session_laps_escapes_the_session_id_into_one_path_segment(install_mock_client) -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(404)

    install_mock_client(handler)

    api_client.put_session_laps("http://example.test", "a/../b?c", b"x")

    assert captured[0].url.raw_path == b"/sessions/a%2F..%2Fb%3Fc/laps"


def test_post_laps_candidates_sends_the_items_with_the_list_timeout(install_mock_client) -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        request.read()
        captured.append(request)
        return httpx.Response(200, json={"items": []})

    install_mock_client(handler)
    items = [{"connect_activity_id": 1, "start_time": "2026-10-10T14:00:00Z"}]

    response = api_client.post_laps_candidates("http://example.test", items)

    assert response.status_code == 200
    (request,) = captured
    assert (request.method, request.url.path) == ("POST", "/laps/candidates")
    assert json.loads(request.content) == {"items": items}
    assert _timeouts(request) == {api_client.LIST_TIMEOUT}


@pytest.mark.parametrize("error", [httpx.ConnectError, httpx.ReadTimeout, httpx.ReadError])
@pytest.mark.parametrize(
    "call",
    [
        lambda: api_client.put_session_laps("http://example.test", "s1", b"x"),
        lambda: api_client.post_laps_candidates("http://example.test", []),
    ],
    ids=["put_session_laps", "post_laps_candidates"],
)
def test_the_laps_calls_wrap_transport_errors_as_api_unreachable(install_mock_client, error, call) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error("boom", request=request)

    install_mock_client(handler)

    with pytest.raises(api_client.ApiUnreachableError) as exc_info:
        call()
    assert exc_info.value.base_url == "http://example.test"
    assert isinstance(exc_info.value.__cause__, error)


def test_the_laps_calls_return_a_non_2xx_reply_unchanged(install_mock_client) -> None:
    install_mock_client(lambda request: httpx.Response(409, json={"detail": "other session"}))

    assert api_client.put_session_laps("http://example.test", "s1", b"x").status_code == 409
    assert api_client.post_laps_candidates("http://example.test", []).status_code == 409


# ---------------------------------------------------------------------------
# GET /state, the determinant profile
# ---------------------------------------------------------------------------


def test_get_state_waits_120_seconds_and_the_list_call_keeps_30(install_mock_client) -> None:
    # GET /state re-reads every run in the 90-day window for critical speed, so its cost grows
    # with the runs in the window: 20.7 to 29.0 s through a server at 50 to 75 runs, within about
    # 1 s of the list call's 30 s. The state call carries its own 120 s timeout; the list call's stays 30 s.
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if request.url.path == "/state":
            return httpx.Response(200, json={})
        return httpx.Response(200, json={"items": [], "next_cursor": None})

    install_mock_client(handler)

    api_client.get_state("http://example.test", as_of=None)
    api_client.list_sessions("http://example.test", since=None, limit=50)

    assert [r.url.path for r in captured] == ["/state", "/sessions"]
    state_timeout, list_timeout = (r.extensions["timeout"] for r in captured)
    assert state_timeout == {"connect": 120.0, "read": 120.0, "write": 120.0, "pool": 120.0}
    assert list_timeout == {"connect": 30.0, "read": 30.0, "write": 30.0, "pool": 30.0}
    assert api_client.STATE_TIMEOUT == 120.0
    assert api_client.LIST_TIMEOUT == 30.0


# ---------------------------------------------------------------------------
# GET /paces, today's training paces (F044)
# ---------------------------------------------------------------------------


def test_get_paces_gets_paces_with_the_state_timeout_and_wraps_transport_errors(install_mock_client) -> None:
    # AC-8: `runcoach paces` reads GET /paces; the call replays the same anchors /state does, so it
    # carries the state call's 120 s timeout. The raw reply comes back unchanged, non-2xx included.
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(503, json={"detail": "busy"})

    install_mock_client(handler)

    response = api_client.get_paces("http://example.test")

    assert response.status_code == 503
    assert [(r.method, r.url.path, r.url.query) for r in captured] == [("GET", "/paces", b"")]
    assert captured[0].extensions["timeout"] == {"connect": 120.0, "read": 120.0, "write": 120.0, "pool": 120.0}

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    install_mock_client(refuse)
    with pytest.raises(api_client.ApiUnreachableError):
        api_client.get_paces("http://example.test")
