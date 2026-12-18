"""Thin httpx wrapper around the backend API's endpoints.

This is the CLI's only call site to the runcoach API (Garmin Connect is reached through
``garmin_connect``). It returns the raw
`httpx.Response` on success and never parses or validates the response
body - that boundary belongs to the caller (see status command / T010-T011).
"""

import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

# A single bare-float timeout applies uniformly to connect/read/write/pool,
# bounding the whole call near 5s total - not a per-phase httpx.Timeout(...)
# object, which could total up to ~20s worst case.
client = httpx.Client(timeout=5.0)

# FIT uploads can be up to 50MB (the API's own upload cap) - the 5s timeout
# above is tuned for the tiny /health payload and is nowhere near enough for
# a large multipart upload on a slow connection. Override just the upload
# call's timeout rather than raising the shared client's default, so /health
# and /status keep their fast, bounded 5s timeout.
UPLOAD_TIMEOUT = 60.0


class ApiUnreachableError(Exception):
    """Raised when the API cannot be reached (connection failure or timeout)."""

    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        super().__init__(f"could not reach API at {base_url}")


def get_health(base_url: str) -> httpx.Response:
    """Call GET {base_url}/health and return the raw response.

    Only network-layer failures (connection refused, bounded timeout, and
    other transport-level errors such as a mid-response connection drop)
    are translated into ApiUnreachableError. Non-2xx responses are returned
    unchanged - status-code and body-shape handling are the caller's job.
    """
    try:
        return client.get(f"{base_url}/health")
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def upload_fit(
    base_url: str, file_path: Path, resting_capture: bool = False
) -> httpx.Response:
    """Upload the FIT file at ``file_path`` via POST {base_url}/sessions.

    Only network-layer failures are translated into ApiUnreachableError.
    Non-2xx responses are returned unchanged - status-code and body-shape
    handling are the caller's job. No FIT-format validation happens here;
    the API owns that.

    ``resting_capture`` is F004's upload-time Tier-1 declaration, sent as a
    form field in the same multipart body as the file. It is always sent, and
    always spelled out as "true"/"false": an *empty* form value is not a bool
    the API's pydantic coercion accepts, so a blank part would be a 422 rather
    than a "no". One wire shape for both answers.
    """
    try:
        with open(file_path, "rb") as f:
            return client.post(
                f"{base_url}/sessions",
                files={"file": (file_path.name, f)},
                data={"resting_capture": "true" if resting_capture else "false"},
                timeout=UPLOAD_TIMEOUT,
            )
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def get_me(base_url: str) -> httpx.Response:
    """Call GET {base_url}/me (the athlete profile and HR anchors) and return the raw response.

    Only network-layer failures are translated into ApiUnreachableError; status and body are the
    caller's job.
    """
    try:
        return client.get(f"{base_url}/me")
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def patch_me(base_url: str, changes: dict) -> httpx.Response:
    """Send ``changes`` as the JSON body of PATCH {base_url}/me and return the raw response.

    ``changes`` maps profile field names to their new values, ``None`` clearing a field. It is sent
    as given; the API validates it. Only network-layer failures are translated into
    ApiUnreachableError.
    """
    try:
        return client.patch(f"{base_url}/me", json=changes)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


# A page of session summaries is computed from each session's records on read; before the
# records index a 200-row page of long runs took about 15 s, so the list call gets its own
# timeout rather than the shared client's 5 s (as the upload call does).
LIST_TIMEOUT = 30.0

# GET /state re-reads every run in the 90-day window for critical speed, so its cost grows with
# the runs in the window. Measured through a server on a copy of the athlete's store on
# 2026-11-02: 20.7 s with 50 runs, 29.0 s with 61 and 28.1 s with 75, at or near the list call's
# 30 s. The state call therefore gets its own, longer timeout.
STATE_TIMEOUT = 120.0


def list_sessions(
    base_url: str, since: str | None, limit: int, include_nights: bool = False
) -> httpx.Response:
    """Call GET {base_url}/sessions?limit=...&since=... and return the raw response.

    ``since`` is the previous page's ``next_cursor``, passed through untouched; ``None`` omits
    the parameter. ``include_nights=True`` adds ``include_nights=true`` so the page lists the
    overnight HRV nights too; when false the parameter is not sent at all, so the request is the
    same as one made without the argument. Only network-layer failures are translated into
    ApiUnreachableError; status and body are the caller's job.
    """
    params: dict[str, str | int] = {"limit": limit}
    if since is not None:
        params["since"] = since
    if include_nights:
        params["include_nights"] = "true"
    try:
        return client.get(f"{base_url}/sessions", params=params, timeout=LIST_TIMEOUT)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


# An archive upload may be up to 1 GiB (the API's import cap), so it gets far more than the 60 s a
# 50 MB FIT upload gets.
IMPORT_UPLOAD_TIMEOUT = 600.0


def start_import(base_url: str, path: Path, upload_name: str | None = None) -> httpx.Response:
    """Upload the zip at ``path`` as the multipart part ``file`` of POST {base_url}/imports.

    ``upload_name`` is the file name sent with the part (the API stores it as ``archive_name``);
    it defaults to ``path``'s own name. Only network-layer failures are translated into
    ApiUnreachableError; status and body are the caller's job.
    """
    try:
        with open(path, "rb") as f:
            return client.post(
                f"{base_url}/imports",
                files={"file": (upload_name or path.name, f, "application/zip")},
                timeout=IMPORT_UPLOAD_TIMEOUT,
            )
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def get_import(base_url: str, import_id: str) -> httpx.Response:
    """Call GET {base_url}/imports/{import_id} and return the raw response.

    The body carries the job's per-file rows, which grow with the archive, so the call uses
    ``LIST_TIMEOUT``. Only network-layer failures are translated into ApiUnreachableError.
    """
    try:
        return client.get(f"{base_url}/imports/{import_id}", timeout=LIST_TIMEOUT)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def get_strava_activity(base_url: str, activity_id: int) -> httpx.Response:
    """Call GET {base_url}/strava-activities/{activity_id} (one Strava archive row) and return the raw
    response.

    Only network-layer failures are translated into ApiUnreachableError; status and body are the
    caller's job.
    """
    try:
        return client.get(f"{base_url}/strava-activities/{activity_id}")
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def list_imports(base_url: str) -> httpx.Response:
    """Call GET {base_url}/imports (newest first, without per-file rows) and return the raw response.

    Only network-layer failures are translated into ApiUnreachableError.
    """
    try:
        return client.get(f"{base_url}/imports", timeout=LIST_TIMEOUT)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def add_hr_history_entry(base_url: str, field: str, value: int, effective_from: str) -> httpx.Response:
    """POST {base_url}/me/hr-history with ``{field, value, effective_from}`` and return the raw response.

    The body is sent as given; the API validates it (201 new, 200 replaced, 422 refused). Only
    network-layer failures are translated into ApiUnreachableError.
    """
    body = {"field": field, "value": value, "effective_from": effective_from}
    try:
        return client.post(f"{base_url}/me/hr-history", json=body)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def list_hr_history(base_url: str) -> httpx.Response:
    """Call GET {base_url}/me/hr-history (every dated HR entry) and return the raw response.

    Only network-layer failures are translated into ApiUnreachableError.
    """
    try:
        return client.get(f"{base_url}/me/hr-history")
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def delete_hr_history_entry(base_url: str, entry_id: int) -> httpx.Response:
    """Call DELETE {base_url}/me/hr-history/{entry_id} and return the raw response (204, or 404).

    Only network-layer failures are translated into ApiUnreachableError.
    """
    try:
        return client.delete(f"{base_url}/me/hr-history/{entry_id}")
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def create_episode(base_url: str, body: dict) -> httpx.Response:
    """POST {base_url}/episodes with ``body`` and return the raw response (201, or 422 refused).

    The body is sent as given; the API validates it. Only network-layer failures are translated
    into ApiUnreachableError.
    """
    try:
        return client.post(f"{base_url}/episodes", json=body)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def list_episodes(base_url: str) -> httpx.Response:
    """Call GET {base_url}/episodes (every episode, by first day) and return the raw response.

    Only network-layer failures are translated into ApiUnreachableError.
    """
    try:
        return client.get(f"{base_url}/episodes")
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def get_episode(base_url: str, episode_id: int) -> httpx.Response:
    """Call GET {base_url}/episodes/{episode_id} and return the raw response (200, or 404).

    Only network-layer failures are translated into ApiUnreachableError.
    """
    try:
        return client.get(f"{base_url}/episodes/{episode_id}")
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def replace_episode(base_url: str, episode_id: int, body: dict) -> httpx.Response:
    """PUT {base_url}/episodes/{episode_id} with ``body`` (a full replace) and return the raw
    response (200, 404, or 422 refused).

    Only network-layer failures are translated into ApiUnreachableError.
    """
    try:
        return client.put(f"{base_url}/episodes/{episode_id}", json=body)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def delete_episode(base_url: str, episode_id: int) -> httpx.Response:
    """Call DELETE {base_url}/episodes/{episode_id} and return the raw response (204, or 404).

    Only network-layer failures are translated into ApiUnreachableError.
    """
    try:
        return client.delete(f"{base_url}/episodes/{episode_id}")
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def suggest_episodes(base_url: str, since: str | None) -> httpx.Response:
    """Call GET {base_url}/episodes/suggestions, with ``since`` as the query parameter when given,
    and return the raw response (200, or 422 on a malformed ``since``).

    ``since`` is sent as given; the API validates it. Only network-layer failures are translated
    into ApiUnreachableError.
    """
    params = {"since": since} if since is not None else None
    try:
        return client.get(f"{base_url}/episodes/suggestions", params=params)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


# A recompute reads the session's records and every stored file's HR values, then writes the load in
# one transaction, so it gets more than the shared client's 5 s (as the list call does).
RECOMPUTE_TIMEOUT = 30.0


def recompute_session_load(base_url: str, session_id: str) -> httpx.Response:
    """Call POST {base_url}/sessions/{session_id}/load/recompute and return the raw response.

    The body is the session's ``SessionLoad`` plus ``changed``. Only network-layer failures
    (timeouts included) are translated into ApiUnreachableError; status and body are the caller's job.
    """
    try:
        return client.post(f"{base_url}/sessions/{session_id}/load/recompute", timeout=RECOMPUTE_TIMEOUT)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def recompute_session_response(base_url: str, session_id: str) -> httpx.Response:
    """Call POST {base_url}/sessions/{session_id}/response/recompute and return the raw response.

    The body is the session's new steady-stretch response row. It reads the session's records, so
    it gets ``RECOMPUTE_TIMEOUT`` as the load recompute does. Only network-layer failures (timeouts
    included) are translated into ApiUnreachableError; status and body are the caller's job.
    """
    try:
        return client.post(f"{base_url}/sessions/{session_id}/response/recompute", timeout=RECOMPUTE_TIMEOUT)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def upload_fit_bytes(base_url: str, data: bytes, *, runs_and_captures_only: bool = True) -> httpx.Response:
    """Upload ``data`` as the multipart part ``file`` of POST {base_url}/sessions.

    For bytes read from a downloaded zip entry. The part's file name is generated per call
    (``garmin-<32 hex>.fit``), never taken from the entry: the API screens a file by its content,
    and an entry name is input the CLI does not pass on. ``runs_and_captures_only`` is sent as a
    form field spelled "true"/"false" (as ``upload_fit`` spells ``resting_capture``, which is not
    sent here). Only network-layer failures are translated into ApiUnreachableError; status and
    body are the caller's job.
    """
    name = f"garmin-{uuid.uuid4().hex}.fit"
    try:
        return client.post(
            f"{base_url}/sessions",
            files={"file": (name, data, "application/octet-stream")},
            data={"runs_and_captures_only": "true" if runs_and_captures_only else "false"},
            timeout=UPLOAD_TIMEOUT,
        )
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def get_openapi(base_url: str) -> httpx.Response:
    """Call GET {base_url}/openapi.json and return the raw response.

    The served schema can be large, so the call gets the list call's timeout. Only network-layer
    failures are translated into ApiUnreachableError; status and body are the caller's job.
    """
    try:
        return client.get(f"{base_url}/openapi.json", timeout=LIST_TIMEOUT)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def put_race_tags(base_url: str, items: list[dict]) -> httpx.Response:
    """Send ``items`` as ``{"items": items}``, the JSON body of PUT {base_url}/race-tags, and return
    the raw response.

    The API matches up to 500 items against the stored sessions in one call, so the call gets the
    list call's timeout. The items are sent as given; the API validates them. Only network-layer
    failures (timeouts included) are translated into ApiUnreachableError.
    """
    try:
        return client.put(f"{base_url}/race-tags", json={"items": items}, timeout=LIST_TIMEOUT)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def get_state(base_url: str, as_of: str | None) -> httpx.Response:
    """Call GET {base_url}/state (the determinant profile: threshold pace, the endurance exponent and
    critical speed) and return the raw response.

    ``as_of`` is sent as given; ``None`` omits it (the API's default is now). The API replays the
    tagged races, threshold workouts and recent runs on each read, and re-reads every run in the
    90-day window for critical speed, so the call gets ``STATE_TIMEOUT`` (120 s). Only network-layer
    failures are translated into ApiUnreachableError; status and body are the caller's job.
    """
    params = {} if as_of is None else {"as_of": as_of}
    try:
        return client.get(f"{base_url}/state", params=params, timeout=STATE_TIMEOUT)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def get_paces(base_url: str) -> httpx.Response:
    """Call GET {base_url}/paces (today's training paces: zones and each workout type) and return the
    raw response.

    The API builds the paces from the same anchors GET /state replays (the threshold and the race
    line), so the call gets ``STATE_TIMEOUT`` (120 s). Only network-layer failures are translated
    into ApiUnreachableError; status and body are the caller's job.
    """
    # AC-8: `runcoach paces` reads the source race and label from this reply.
    try:
        return client.get(f"{base_url}/paces", timeout=STATE_TIMEOUT)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def get_workout_shape(base_url: str, name: str, params: dict[str, str | int]) -> httpx.Response:
    """Call GET {base_url}/workouts/shapes/{name} with ``params`` as the query string (work_s, reps,
    rep_s, recovery_s, date) and return the raw response.

    The shape's paces come from the same anchors GET /paces builds from, so the call gets
    ``STATE_TIMEOUT``. Only network-layer failures are translated into ApiUnreachableError; status
    and body are the caller's job.
    """
    # AC-4, AC-5: the CLI reads the workout's steps and targets from this reply.
    try:
        return client.get(f"{base_url}/workouts/shapes/{name}", params=params, timeout=STATE_TIMEOUT)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def put_goal(base_url: str, body: dict) -> httpx.Response:
    """Send ``body`` (the race and an optional goal time) as the JSON body of PUT {base_url}/goal and
    return the raw response.

    The body is sent as given; the API validates it. The route replays every tagged race on the
    read, as ``GET /state`` does, so the call gets the list call's timeout. Only network-layer
    failures are translated into ApiUnreachableError; status and body are the caller's job.
    """
    try:
        return client.put(f"{base_url}/goal", json=body, timeout=LIST_TIMEOUT)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def get_goal(base_url: str, as_of: str | None) -> httpx.Response:
    """Call GET {base_url}/goal (the active goal race with its projection) and return the raw response.

    ``as_of`` is sent as given; ``None`` omits it (the API's default is now). The route replays every
    tagged race on each read, so the call gets the list call's timeout. Only network-layer failures
    are translated into ApiUnreachableError; status and body (a 404 included) are the caller's job.
    """
    params = {} if as_of is None else {"as_of": as_of}
    try:
        return client.get(f"{base_url}/goal", params=params, timeout=LIST_TIMEOUT)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def post_goal_preview(base_url: str, body: dict, as_of: str | None) -> httpx.Response:
    """Send ``body`` as the JSON body of POST {base_url}/goal/preview (a projection, nothing stored)
    and return the raw response.

    ``as_of`` is sent as given; ``None`` omits it. The body is sent as given; the API validates it.
    The route replays every tagged race on the read, so the call gets the list call's timeout. Only
    network-layer failures are translated into ApiUnreachableError; status and body are the caller's
    job.
    """
    params = {} if as_of is None else {"as_of": as_of}
    try:
        return client.post(f"{base_url}/goal/preview", json=body, params=params, timeout=LIST_TIMEOUT)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def put_session_laps(base_url: str, session_id: str, data: bytes) -> httpx.Response:
    """Send ``data`` (one FIT file) as the multipart part ``file`` of PUT
    {base_url}/sessions/{session_id}/laps and return the raw response.

    ``session_id`` is escaped into one path segment. The part's file name is generated per call, as
    ``upload_fit_bytes`` names it. The API decodes the whole file, so the call gets the upload
    timeout. Only network-layer failures (timeouts included) are translated into
    ApiUnreachableError; status and body are the caller's job.
    """
    name = f"garmin-{uuid.uuid4().hex}.fit"
    try:
        return client.put(
            f"{base_url}/sessions/{quote(session_id, safe='')}/laps",
            files={"file": (name, data, "application/octet-stream")},
            timeout=UPLOAD_TIMEOUT,
        )
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def post_laps_candidates(base_url: str, items: list[dict]) -> httpx.Response:
    """Send ``items`` as ``{"items": items}``, the JSON body of POST {base_url}/laps/candidates, and
    return the raw response.

    The API matches up to 500 items against the stored sessions in one read-only call, so the call
    gets the list call's timeout. The items are sent as given; the API validates them. Only
    network-layer failures (timeouts included) are translated into ApiUnreachableError.
    """
    try:
        return client.post(f"{base_url}/laps/candidates", json={"items": items}, timeout=LIST_TIMEOUT)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def list_resting_hr(base_url: str, since: str | None, until: str | None) -> httpx.Response:
    """Call GET {base_url}/resting-hr, with ``since`` and ``until`` as query parameters when given,
    and return the raw response (200, or 422 on a refused ``since`` or ``until``).

    Each value is sent as given, an empty one included; the API validates them. The route serves
    every stored row of the range in one unpaged body, so the call gets the list call's timeout.
    Only network-layer failures (timeouts included) are translated into ApiUnreachableError.
    """
    params = {name: value for name, value in (("since", since), ("until", until)) if value is not None}
    try:
        return client.get(f"{base_url}/resting-hr", params=params or None, timeout=LIST_TIMEOUT)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def get_response_metrics(base_url: str, since: str | None, until: str | None) -> httpx.Response:
    """Call GET {base_url}/metrics/response, with ``since`` as ``from`` and ``until`` as ``to`` when
    given, and return the raw response (200, or 422 on a refused date or range).

    Each value is sent as given; the API validates it. The route reads the saved summary rows of up
    to 260 weeks into one body, so the call gets the list call's timeout. Only network-layer failures
    (timeouts included) are translated into ApiUnreachableError.
    """
    params = {name: value for name, value in (("from", since), ("to", until)) if value is not None}
    try:
        return client.get(f"{base_url}/metrics/response", params=params or None, timeout=LIST_TIMEOUT)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def get_buildups(base_url: str, since: str | None, until: str | None) -> httpx.Response:
    """Call GET {base_url}/metrics/buildups, with ``since`` as ``from`` and ``until`` as ``to`` when
    given, and return the raw response (200, or 422 on a refused date or range).

    Each value is sent as given; the API validates it. The route reads the whole history into one
    body, so the call gets the list call's timeout. Only network-layer failures (timeouts included)
    are translated into ApiUnreachableError.
    """
    params = {name: value for name, value in (("from", since), ("to", until)) if value is not None}
    try:
        return client.get(f"{base_url}/metrics/buildups", params=params or None, timeout=LIST_TIMEOUT)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


# ---------------------------------------------------------------------------
# Courses (F042): POST /courses, POST /courses/from-run, GET /courses, PUT and DELETE /goal/course,
# and GET /sessions?on=. Each returns the raw response; only network-layer failures are translated
# into ApiUnreachableError.
# ---------------------------------------------------------------------------


def upload_course(base_url: str, file_path: Path, name: str | None) -> httpx.Response:
    """Upload the GPX file at ``file_path`` as the multipart part ``file`` of POST {base_url}/courses,
    with ``name`` as a form field when given (absent, the API takes the file's own name). A file may
    be up to the upload ceiling, so the call gets the FIT upload's timeout."""
    data = {} if name is None else {"name": name}
    try:
        with open(file_path, "rb") as f:
            return client.post(
                f"{base_url}/courses",
                files={"file": (file_path.name, f, "application/gpx+xml")},
                data=data,
                timeout=UPLOAD_TIMEOUT,
            )
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def add_course_from_run(base_url: str, session_id: str, name: str | None) -> httpx.Response:
    """Send ``{"session_id", "name"}`` to POST {base_url}/courses/from-run. The route computes the
    run's features (about 0.1 to 0.8 s on the athlete's runs), so the call gets the list call's
    timeout."""
    try:
        return client.post(
            f"{base_url}/courses/from-run", json={"session_id": session_id, "name": name}, timeout=LIST_TIMEOUT
        )
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def list_courses(base_url: str) -> httpx.Response:
    """Call GET {base_url}/courses (every stored course, newest first, a plain array)."""
    try:
        return client.get(f"{base_url}/courses")
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def put_goal_course(base_url: str, course_id: str) -> httpx.Response:
    """Send ``{"course_id"}`` to PUT {base_url}/goal/course. The route serves the goal with its
    projection, replaying every tagged race as ``GET /goal`` does, so the call gets the list call's
    timeout."""
    try:
        return client.put(f"{base_url}/goal/course", json={"course_id": course_id}, timeout=LIST_TIMEOUT)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def delete_goal_course(base_url: str) -> httpx.Response:
    """Call DELETE {base_url}/goal/course; served like ``put_goal_course``, with its timeout."""
    try:
        return client.delete(f"{base_url}/goal/course", timeout=LIST_TIMEOUT)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def list_sessions_on(base_url: str, day: str, since: str | None, limit: int) -> httpx.Response:
    """Call GET {base_url}/sessions?on=DAY&limit=...&since=... (the sessions starting on that day in
    the athlete's timezone, which the server applies) and return the raw response. ``day`` is sent as
    given; the API refuses a malformed one with a 422."""
    params: dict[str, str | int] = {"on": day, "limit": limit}
    if since is not None:
        params["since"] = since
    try:
        return client.get(f"{base_url}/sessions", params=params, timeout=LIST_TIMEOUT)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


# ---------------------------------------------------------------------------
# Readiness (F047): GET /readiness and POST /wellness. Each returns the raw response; only
# network-layer failures are translated into ApiUnreachableError.
# ---------------------------------------------------------------------------


def get_readiness(base_url: str, day: str | None, workout: str) -> httpx.Response:
    """Call GET {base_url}/readiness with ``workout`` and ``day`` (omitted when ``None``; the API's
    default is the athlete's local today) as the query string and return the raw response.

    Each value is sent as given (``workout`` is the planned workout's kind); the API validates it. The
    route reads the HRV verdict, the resting-HR window, the recent sessions' loads and the feel
    answers on each call, so the call gets the list call's timeout. Only network-layer failures
    (timeouts included) are translated into ApiUnreachableError; status and body are the caller's job.
    """
    # AC-3: `runcoach ready` prints the four signal lines from this reply.
    params = {"workout": workout} if day is None else {"workout": workout, "day": day}
    try:
        return client.get(f"{base_url}/readiness", params=params, timeout=LIST_TIMEOUT)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc


def post_wellness(base_url: str, body: dict[str, Any]) -> httpx.Response:
    """Send ``body`` (the day's feel answers) as the JSON body of POST {base_url}/wellness and return
    the raw response.

    The body is sent as given; the API validates it. Only network-layer failures are translated into
    ApiUnreachableError; status and body are the caller's job.
    """
    # AC-1: the morning answers are stored through this call.
    try:
        return client.post(f"{base_url}/wellness", json=body)
    except httpx.TransportError as exc:
        raise ApiUnreachableError(base_url) from exc
