"""``runcoach course`` and the course forms of ``runcoach goal`` (F042 AC7, reference section 5).

Every test runs the real command against a fake API (``install_mock_client``), with bodies shaped as
the contract's ``Course``, ``PaceTarget`` (with ``course``), ``GoalContract`` (with
``course_carried``) and ``SessionPage`` serve them. The ``PaceTarget`` bodies are ``test_goal.py``'s
fitted-line E2 half, loaded by path, with reference section 6's C1 course (and a run course and C9
downhill) attached. The lines compared are written here from reference section 5's list: name,
source, length and stretch, climb, descent and net change, interpolated share, and "hills add M:SS
(x.x %)".

Probe table for the ``--run`` resolver (what it reads, and what each input must do):

| input | expected |
|---|---|
| ``YYYY-MM-DD`` with one running session that day (and a walk) | ``GET /sessions?on=DATE`` once, the run added by id |
| ``YYYY-MM-DD`` with none running (only a walk) | "no run on DATE", exit 1, nothing posted |
| ``YYYY-MM-DD`` with two runs | each ID, start time (the computer's local zone, as ``runcoach sessions`` prints it) and distance, exit 1, nothing posted |
| a page holding a session days away from DATE (an API that ignores ``on``) | the older-API message, exit 1, nothing posted |
| anything else (a session id) | posted as the id, no session list read |
| a 404 ``Not Found`` on ``/courses`` | the older-API message, exit 1 |
"""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest
from runcoach_cli.commands import sessions
from runcoach_cli.main import app
from typer.testing import CliRunner

pytestmark = pytest.mark.usefixtures("prewritten_config")

HERE = Path(__file__).parent


def _load_by_path(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


goal_tests = _load_by_path("cli_goal_tests_for_course", HERE / "test_goal.py")
FITTED: dict[str, Any] = goal_tests.FITTED
FITTED_LINES: list[str] = goal_tests.FITTED_LINES
_contract = goal_tests._contract
HALF_M = goal_tests.HALF_M

runner = CliRunner()

OLDER_API = "this API has no /courses"
HEAD = "Goal 2027-04-11 Vancouver Half: 21.1 km, goal time 1:31:40"
HILLS_ASSUMES = FITTED_LINES[-1].replace("Assumes: a flat course,", "Assumes: hills priced by grade only (not footing or surface),")


def _course(**over: Any) -> dict[str, Any]:
    body = {
        "id": "c1",
        "name": "C1",
        "source": "gpx",
        "source_session_id": None,
        "length_m": 21097.5,
        "climb_m": 39.8,
        "descent_m": 39.2,
        "net_elevation_m": 0.0,
        "hill_ratio": 1.001903,
        "interpolated_fraction": 0.0,
        "clamped_fraction": 0.0,
        "created_at": "2026-11-29T10:00:00+00:00",
    }
    body.update(over)
    return body


RUN_COURSE = _course(
    id="c2",
    name="Whistler Half",
    source="run",
    source_session_id="s-whistler",
    length_m=21020.0,
    climb_m=317.0,
    descent_m=320.4,
    net_elevation_m=-3.2,
    hill_ratio=1.024692,
    clamped_fraction=0.0014,
)

C1_SUMMARY = "c1  C1 (gpx): 21.10 km, climb 40 m, descent 39 m, net 0 m, hill ratio 1.0019, interpolated 0.0 %"
RUN_SUMMARY = (
    "c2  Whistler Half (run): 21.02 km, climb 317 m, descent 320 m, net -3 m, hill ratio 1.0247, "
    "interpolated 0.0 %, clamped 0.1 %"
)


def _target_course(course: dict[str, Any], hills_add_s: float | None, hills_add_fraction: float | None) -> dict:
    return {
        "course_id": course["id"],
        "name": course["name"],
        "source": course["source"],
        "length_m": course["length_m"],
        "stretch": HALF_M / course["length_m"] - 1,
        "climb_m": course["climb_m"],
        "descent_m": course["descent_m"],
        "net_elevation_m": course["net_elevation_m"],
        "hill_ratio": course["hill_ratio"],
        "d_eq_m": course["hill_ratio"] * HALF_M,
        "interpolated_fraction": course["interpolated_fraction"],
        "clamped_fraction": course["clamped_fraction"],
        "hills_add_s": hills_add_s,
        "hills_add_fraction": hills_add_fraction,
    }


def _on_course(course: dict[str, Any], hills_add_s: float | None = 11.224411, hills_add_fraction: float | None = 0.002025) -> dict:
    """``FITTED`` read on ``course``: the served ``course`` and ``hills_by_grade_only`` first."""
    body = copy.deepcopy(FITTED)
    body["course"] = _target_course(course, hills_add_s, hills_add_fraction)
    body["assumptions"] = ["hills_by_grade_only", *body["assumptions"][1:]]
    return body


C1_LINE = (
    "Course C1 (gpx): 21.10 km, stretched 0.0 % to the race distance, climb 40 m, descent 39 m, net 0 m, "
    "interpolated 0.0 %, hills add +0:11 (+0.2 %)"
)
RUN_LINE = (
    "Course Whistler Half (run): 21.02 km, stretched +0.4 % to the race distance, climb 317 m, descent 320 m, "
    "net -3 m, interpolated 0.0 %, clamped 0.1 %, hills add +2:20 (+2.6 %)"
)
C1_GOAL_LINES = [HEAD, C1_LINE, *FITTED_LINES[:-1], HILLS_ASSUMES]


def _contract_with(target: dict[str, Any], course_carried: bool | None = None) -> dict[str, Any]:
    body = _contract(target)
    body["course_carried"] = course_carried
    return body


def _session(session_id: str, start: str, sport: str = "running", distance_m: float | None = 21020.0, name: str | None = "Run") -> dict:
    return {
        "session_id": session_id,
        "start_time": start,
        "sport": sport,
        "activity_tag": None,
        "name": name,
        "distance_m": distance_m,
        "duration_s": None if distance_m is None else 5600.0,
        "avg_pace_s_per_km": None,
        "quality_flags": [],
        "workout_id": None,
    }


def _page(*items: dict) -> httpx.Response:
    return httpx.Response(200, json={"items": list(items), "next_cursor": None})


class Api:
    """A fake API keyed ``"METHOD /path"``: records every request, answers from ``responses``."""

    def __init__(self, responses: dict[str, httpx.Response | Exception]) -> None:
        self.responses = responses
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answer = self.responses.get(f"{request.method} {request.url.path}")
        if answer is None:
            raise AssertionError(f"unexpected request {request.method} {request.url}")
        if isinstance(answer, Exception):
            raise answer
        return answer

    @property
    def calls(self) -> list[str]:
        return [f"{request.method} {request.url.path}" for request in self.requests]

    def body(self, call: str) -> Any:
        [request] = [r for r in self.requests if f"{r.method} {r.url.path}" == call]
        return json.loads(request.read())


def _install(install_mock_client, **responses: httpx.Response | Exception) -> Api:
    keyed = {}
    for key, value in responses.items():
        method, _, path = key.partition(" ")
        keyed[f"{method} {path}"] = value
    api = Api(keyed)
    install_mock_client(api)
    return api


def _invoke(install_mock_client, responses: dict[str, httpx.Response | Exception], args: list[str]):
    api = Api(dict(responses))
    install_mock_client(api)
    return api, runner.invoke(app, args)


# ---------------------------------------------------------------------------
# runcoach course add / runcoach course
# ---------------------------------------------------------------------------


def test_course_add_file_prints_the_course(install_mock_client, tmp_path: Path) -> None:
    """``course add FILE.gpx`` posts the file's bytes as the multipart ``file`` part (with ``name``
    when given) and prints the stored course; a 200 (the same bytes again) says the course was
    already stored, its first name kept."""
    gpx = tmp_path / "whistler.gpx"
    gpx.write_bytes(b"<gpx>bytes</gpx>")
    api, result = _invoke(install_mock_client, {"POST /courses": httpx.Response(201, json=_course())}, ["course", "add", str(gpx)])
    assert result.exit_code == 0, result.output
    assert api.calls == ["POST /courses"]
    sent = api.requests[0].read()
    assert b'name="file"; filename="whistler.gpx"' in sent and b"<gpx>bytes</gpx>" in sent
    assert b'name="name"' not in sent
    assert result.stdout.splitlines() == [f"Added course {C1_SUMMARY}"]

    api, result = _invoke(
        install_mock_client,
        {"POST /courses": httpx.Response(200, json=_course())},
        ["course", "add", str(gpx), "--name", "Whistler"],
    )
    assert result.exit_code == 0, result.output
    sent = api.requests[0].read()
    assert b'name="name"' in sent and b"Whistler" in sent
    assert result.stdout.splitlines() == [f"Already stored (its first name kept): {C1_SUMMARY}"]

    # A refused file prints the API's own message and exits 1; a missing file exits 2 unsent.
    refused = httpx.Response(422, json={"detail": {"code": "course_point_invalid", "message": "point 3 has no ele", "index": 3}})
    api, result = _invoke(install_mock_client, {"POST /courses": refused}, ["course", "add", str(gpx)])
    assert result.exit_code == 1, result.output
    assert "course_point_invalid: point 3 has no ele" in result.stderr
    api, result = _invoke(install_mock_client, {}, ["course", "add", str(tmp_path / "missing.gpx")])
    assert result.exit_code == 2, result.output
    assert api.calls == []


def test_course_add_run_date_finds_the_local_day(install_mock_client) -> None:
    """``--run 2026-06-06`` asks ``GET /sessions?on=2026-06-06`` (the server applies the timezone;
    the CLI sends the date as given) and adds the one running session that day by its id; a walk the
    same day is not a run. A run at 23:30 Vancouver time is served for its local date although its
    UTC start is the next day."""
    page = _page(
        _session("s-late", "2026-06-07T06:30:00+00:00"),
        _session("s-walk", "2026-06-06T15:00:00+00:00", sport="other", distance_m=None),
    )
    api, result = _invoke(
        install_mock_client,
        {"GET /sessions": page, "POST /courses/from-run": httpx.Response(201, json=RUN_COURSE)},
        ["course", "add", "--run", "2026-06-06", "--name", "Whistler Half"],
    )
    assert result.exit_code == 0, result.output
    assert api.calls == ["GET /sessions", "POST /courses/from-run"]
    params = api.requests[0].url.params
    assert params.get("on") == "2026-06-06" and params.get("include_nights") is None
    assert api.body("POST /courses/from-run") == {"session_id": "s-late", "name": "Whistler Half"}
    assert result.stdout.splitlines() == [f"Added course {RUN_SUMMARY}"]


def test_course_add_run_id(install_mock_client) -> None:
    """Anything that is not ``YYYY-MM-DD`` is a session id, posted as given with no session list
    read; an unknown id prints "no session <id>" and exits 1."""
    api, result = _invoke(
        install_mock_client,
        {"POST /courses/from-run": httpx.Response(200, json=RUN_COURSE)},
        ["course", "add", "--run", "s-whistler"],
    )
    assert result.exit_code == 0, result.output
    assert api.calls == ["POST /courses/from-run"]
    assert api.body("POST /courses/from-run") == {"session_id": "s-whistler", "name": None}
    assert result.stdout.splitlines() == [f"Already stored (its first name kept): {RUN_SUMMARY}"]

    api, result = _invoke(
        install_mock_client,
        {"POST /courses/from-run": httpx.Response(404, json={"detail": "session_not_found"})},
        ["course", "add", "--run", "2026-06-06T07:00"],
    )
    assert result.exit_code == 1, result.output
    assert "no session 2026-06-06T07:00" in result.stderr

    not_graded = httpx.Response(
        422,
        json={"detail": {"code": "course_run_not_graded", "message": "the run is graded over 0.998300 of its distance", "gap_coverage": 0.9983}},
    )
    api, result = _invoke(install_mock_client, {"POST /courses/from-run": not_graded}, ["course", "add", "--run", "s-x"])
    assert result.exit_code == 1, result.output
    assert "course_run_not_graded: the run is graded over 0.998300 of its distance" in result.stderr


def test_course_add_run_no_run_exits_1(install_mock_client) -> None:
    """A day with no running session (a walk only, or nothing) prints "no run on DATE" and exits 1
    before any course is posted."""
    for page in (_page(_session("s-walk", "2026-06-06T15:00:00+00:00", sport="other", distance_m=None)), _page()):
        api, result = _invoke(install_mock_client, {"GET /sessions": page}, ["course", "add", "--run", "2026-06-06"])
        assert result.exit_code == 1, result.output
        assert "no run on 2026-06-06" in result.stderr
        assert api.calls == ["GET /sessions"]


def test_course_add_run_two_runs_lists_both_and_stores_nothing(install_mock_client, monkeypatch) -> None:
    """Two runs on the day list each ID, start time and distance, and exit 1 before any course is
    posted; ``goal course`` and ``goal preview`` stop the same way. The start times print as
    ``runcoach sessions`` prints them: ``YYYY-MM-DD HH:MM`` in the computer's local zone
    (``sessions.LOCAL_ZONE``, here America/Vancouver, UTC-8 on 2025-11-20 in every tzdata), with no
    zone label. The evening run starts at 05:10 on 2025-11-21 in UTC and prints 21:10 on the 20th."""
    monkeypatch.setattr(sessions, "LOCAL_ZONE", ZoneInfo("America/Vancouver"))
    page = _page(
        _session("s-pm", "2025-11-21T05:10:00+00:00", distance_m=8012.0, name="Shakeout"),
        _session("s-am", "2025-11-20T16:00:00+00:00", distance_m=21020.0),
    )
    expected = [
        "2 runs on 2025-11-20; give one ID with --run:",
        "  s-pm  2025-11-20 21:10  8.01 km  Shakeout",
        "  s-am  2025-11-20 08:00  21.02 km  Run",
    ]
    for args in (
        ["course", "add", "--run", "2025-11-20"],
        ["goal", "course", "--run", "2025-11-20"],
        ["goal", "preview", "half", "--run", "2025-11-20"],
    ):
        api, result = _invoke(install_mock_client, {"GET /sessions": page}, args)
        assert result.exit_code == 1, result.output
        assert result.stdout.splitlines() == expected, result.stdout
        assert api.calls == ["GET /sessions"], api.calls


def test_course_list(install_mock_client) -> None:
    """``runcoach course`` lists every course as served (newest first), one line each; none says how
    to add one."""
    api, result = _invoke(install_mock_client, {"GET /courses": httpx.Response(200, json=[RUN_COURSE, _course()])}, ["course"])
    assert result.exit_code == 0, result.output
    assert api.calls == ["GET /courses"]
    assert result.stdout.splitlines() == [RUN_SUMMARY, C1_SUMMARY]

    api, result = _invoke(install_mock_client, {"GET /courses": httpx.Response(200, json=[])}, ["course"])
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == ["No courses. Add one with runcoach course add FILE.gpx or --run DATE|ID."]


# ---------------------------------------------------------------------------
# runcoach goal course / preview / show / set
# ---------------------------------------------------------------------------


def test_goal_course_each_form_and_clear(install_mock_client, tmp_path: Path) -> None:
    """``goal course FILE.gpx``, ``--run DATE|ID`` add the course first and attach it; ``--course-id``
    attaches a stored one; ``--clear`` detaches. Each prints the goal as served. Two forms at once, or
    none, exit 2 before any request; no goal, an unknown course, a course off the distance and a goal
    changed meanwhile each exit 1 with their reason."""
    attached = httpx.Response(200, json=_contract_with(_on_course(_course())))
    gpx = tmp_path / "c1.gpx"
    gpx.write_bytes(b"<gpx/>")

    api, result = _invoke(install_mock_client, {"POST /courses": httpx.Response(201, json=_course()), "PUT /goal/course": attached}, ["goal", "course", str(gpx)])
    assert result.exit_code == 0, result.output
    assert api.calls == ["POST /courses", "PUT /goal/course"]
    assert api.body("PUT /goal/course") == {"course_id": "c1"}
    assert result.stdout.splitlines() == [f"Added course {C1_SUMMARY}", *C1_GOAL_LINES]

    page = _page(_session("s-whistler", "2026-06-06T15:00:00+00:00"))
    api, result = _invoke(
        install_mock_client,
        {"GET /sessions": page, "POST /courses/from-run": httpx.Response(201, json=_course()), "PUT /goal/course": attached},
        ["goal", "course", "--run", "2026-06-06"],
    )
    assert result.exit_code == 0, result.output
    assert api.calls == ["GET /sessions", "POST /courses/from-run", "PUT /goal/course"]
    assert api.body("POST /courses/from-run") == {"session_id": "s-whistler", "name": None}

    api, result = _invoke(
        install_mock_client,
        {"POST /courses/from-run": httpx.Response(200, json=_course()), "PUT /goal/course": attached},
        ["goal", "course", "--run", "s-whistler"],
    )
    assert result.exit_code == 0, result.output
    assert api.calls == ["POST /courses/from-run", "PUT /goal/course"]

    api, result = _invoke(install_mock_client, {"PUT /goal/course": attached}, ["goal", "course", "--course-id", "c1"])
    assert result.exit_code == 0, result.output
    assert api.calls == ["PUT /goal/course"]
    assert result.stdout.splitlines() == C1_GOAL_LINES

    flat = httpx.Response(200, json=_contract_with(FITTED))
    api, result = _invoke(install_mock_client, {"DELETE /goal/course": flat}, ["goal", "course", "--clear"])
    assert result.exit_code == 0, result.output
    assert api.calls == ["DELETE /goal/course"]
    assert result.stdout.splitlines() == [HEAD, *FITTED_LINES]

    for args in (["goal", "course"], ["goal", "course", "--course-id", "c1", "--clear"], ["goal", "course", str(gpx), "--run", "s-x"]):
        api, result = _invoke(install_mock_client, {}, args)
        assert result.exit_code == 2, (args, result.output)
        assert api.calls == []

    refusals = [
        (httpx.Response(404, json={"detail": "no_goal"}), "No goal set. Set one with runcoach goal set."),
        (httpx.Response(404, json={"detail": "course_not_found"}), "no course c9"),
        (
            httpx.Response(422, json={"detail": {"code": "course_length_mismatch", "message": "the course is 20000.0 m against the race's 21097.5 m, more than 5 % off", "length_m": 20000.0, "distance_m": 21097.5}}),
            "course_length_mismatch: the course is 20000.0 m against the race's 21097.5 m, more than 5 % off",
        ),
        (httpx.Response(409, json={"detail": "goal_changed"}), "the goal changed while this ran; nothing was stored, run it again"),
    ]
    for answer, words in refusals:
        api, result = _invoke(install_mock_client, {"PUT /goal/course": answer}, ["goal", "course", "--course-id", "c9"])
        assert result.exit_code == 1, result.output
        assert words in result.stderr, result.stderr
        assert result.stdout == ""


def test_goal_preview_course_run_and_course_id(install_mock_client, tmp_path: Path) -> None:
    """``preview half --course FILE.gpx`` and ``--run`` add the course first (so this preview stores
    one) and post its id as ``course_id``; ``--course-id`` posts the id alone, nothing added. The
    preview prints the course line under its head."""
    gpx = tmp_path / "c1.gpx"
    gpx.write_bytes(b"<gpx/>")
    preview = copy.deepcopy(_on_course(_course()))
    preview["race"] = {"date": "2026-10-14", "distance_m": HALF_M, "name": None}
    answer = httpx.Response(200, json=preview)
    head = "Preview 2026-10-14: 21.1 km, goal time 1:31:40"

    api, result = _invoke(install_mock_client, {"POST /courses": httpx.Response(201, json=_course()), "POST /goal/preview": answer}, ["goal", "preview", "half", "--course", str(gpx)])
    assert result.exit_code == 0, result.output
    assert api.calls == ["POST /courses", "POST /goal/preview"]
    assert api.body("POST /goal/preview") == {"race": {"distance_m": HALF_M}, "course_id": "c1"}
    assert result.stdout.splitlines() == [f"Added course {C1_SUMMARY}", head, C1_LINE, *FITTED_LINES[:-1], HILLS_ASSUMES]

    page = _page(_session("s-whistler", "2026-06-06T15:00:00+00:00"))
    api, result = _invoke(
        install_mock_client,
        {"GET /sessions": page, "POST /courses/from-run": httpx.Response(200, json=_course()), "POST /goal/preview": answer},
        ["goal", "preview", "half", "--run", "2026-06-06", "--as-of", "2026-10-14"],
    )
    assert result.exit_code == 0, result.output
    assert api.calls == ["GET /sessions", "POST /courses/from-run", "POST /goal/preview"]
    assert api.requests[-1].url.params.get("as_of") == "2026-10-14"
    assert api.body("POST /goal/preview")["course_id"] == "c1"

    api, result = _invoke(install_mock_client, {"POST /goal/preview": answer}, ["goal", "preview", "half", "--course-id", "c1"])
    assert result.exit_code == 0, result.output
    assert api.calls == ["POST /goal/preview"]
    assert api.body("POST /goal/preview") == {"race": {"distance_m": HALF_M}, "course_id": "c1"}
    assert result.stdout.splitlines() == [head, C1_LINE, *FITTED_LINES[:-1], HILLS_ASSUMES]

    api, result = _invoke(install_mock_client, {}, ["goal", "preview", "half", "--course-id", "c1", "--run", "s-x"])
    assert result.exit_code == 2, result.output
    assert api.calls == []

    api, result = _invoke(
        install_mock_client,
        {"POST /goal/preview": httpx.Response(404, json={"detail": "course_not_found"})},
        ["goal", "preview", "half", "--course-id", "c9"],
    )
    assert result.exit_code == 1, result.output
    assert "no course c9" in result.stderr


def test_goal_prints_the_course_line(install_mock_client) -> None:
    """``runcoach goal`` prints the course line under the head: name, source, length and stretch,
    climb, descent and net change, interpolated share (and the clamped share when there is one), and
    "hills add M:SS (x.x %)", signed; a downhill course reads negative; a null hills figure says it
    is unavailable. ``hills_by_grade_only`` leads the assumptions in words."""
    api, result = _invoke(install_mock_client, {"GET /goal": httpx.Response(200, json=_contract_with(_on_course(_course())))}, ["goal"])
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == C1_GOAL_LINES

    run = _on_course(RUN_COURSE, hills_add_s=140.2, hills_add_fraction=0.0259)
    api, result = _invoke(install_mock_client, {"GET /goal": httpx.Response(200, json=_contract_with(run))}, ["goal"])
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines()[1] == RUN_LINE

    c9 = _course(id="c9", name="C9", climb_m=0.0, descent_m=199.147, net_elevation_m=-200.0, hill_ratio=0.949824, interpolated_fraction=0.0)
    downhill = _on_course(c9, hills_add_s=-295.404728, hills_add_fraction=-0.0533)
    api, result = _invoke(install_mock_client, {"GET /goal": httpx.Response(200, json=_contract_with(downhill))}, ["goal"])
    assert result.stdout.splitlines()[1] == (
        "Course C9 (gpx): 21.10 km, stretched 0.0 % to the race distance, climb 0 m, descent 199 m, net -200 m, "
        "interpolated 0.0 %, hills add -4:55 (-5.3 %)"
    )

    sparse = _on_course(_course(interpolated_fraction=1.0, length_m=20850.0), hills_add_s=None, hills_add_fraction=None)
    api, result = _invoke(install_mock_client, {"GET /goal": httpx.Response(200, json=_contract_with(sparse))}, ["goal"])
    assert result.stdout.splitlines()[1] == (
        "Course C1 (gpx): 20.85 km, stretched +1.2 % to the race distance, climb 40 m, descent 39 m, net 0 m, "
        "interpolated 100.0 %, hills add unavailable"
    )


def test_goal_set_prints_course_kept(install_mock_client) -> None:
    """``goal set`` with the same date and distance: the API keeps the course (``course_carried``
    true) and the CLI prints "course kept: <name>" after the goal's lines."""
    before = httpx.Response(200, json=_contract_with(_on_course(_course())))
    after = httpx.Response(200, json=_contract_with(_on_course(_course()), course_carried=True))
    api, result = _invoke(install_mock_client, {"GET /goal": before, "PUT /goal": after}, ["goal", "set", "half", "--date", "2027-04-11", "--time", "1:31:40"])
    assert result.exit_code == 0, result.output
    assert api.calls == ["GET /goal", "PUT /goal"]
    assert result.stdout.splitlines() == [*C1_GOAL_LINES, "course kept: C1"]


def test_goal_set_prints_course_dropped(install_mock_client) -> None:
    """``goal set`` with a new date: the API drops the course (``course_carried`` false) and the CLI
    prints "course dropped: <name> (a different race)", the name read from the goal before the set;
    with no course before (``course_carried`` null) nothing is said, and no goal before is fine."""
    before = httpx.Response(200, json=_contract_with(_on_course(RUN_COURSE)))
    after = httpx.Response(200, json=_contract_with(FITTED, course_carried=False))
    api, result = _invoke(install_mock_client, {"GET /goal": before, "PUT /goal": after}, ["goal", "set", "half", "--date", "2027-05-02"])
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [HEAD, *FITTED_LINES, "course dropped: Whistler Half (a different race)"]

    for first in (httpx.Response(404, json={"detail": "no_goal"}), httpx.Response(200, json=_contract_with(FITTED))):
        api, result = _invoke(
            install_mock_client,
            {"GET /goal": first, "PUT /goal": httpx.Response(200, json=_contract_with(FITTED, course_carried=None))},
            ["goal", "set", "half", "--date", "2027-05-02"],
        )
        assert result.exit_code == 0, result.output
        assert result.stdout.splitlines() == [HEAD, *FITTED_LINES]


def test_api_without_courses_exits_1(install_mock_client, tmp_path: Path) -> None:
    """An API from before ``/courses`` answers 404 ``Not Found`` there, and ignores ``on`` on
    ``GET /sessions`` (serving sessions from other days): each command says the API has no
    ``/courses`` and exits 1, nothing attached or previewed."""
    gpx = tmp_path / "c1.gpx"
    gpx.write_bytes(b"<gpx/>")
    missing = httpx.Response(404, json={"detail": "Not Found"})
    for responses, args in (
        ({"GET /courses": missing}, ["course"]),
        ({"POST /courses": missing}, ["course", "add", str(gpx)]),
        ({"POST /courses/from-run": missing}, ["course", "add", "--run", "s-x"]),
        ({"POST /courses": missing}, ["goal", "course", str(gpx)]),
        ({"PUT /goal/course": missing}, ["goal", "course", "--course-id", "c1"]),
        ({"DELETE /goal/course": missing}, ["goal", "course", "--clear"]),
        ({"POST /courses": missing}, ["goal", "preview", "half", "--course", str(gpx)]),
        # The older preview body forbids extra fields: course_id is a pydantic 422 extra_forbidden.
        (
            {
                "POST /goal/preview": httpx.Response(
                    422,
                    json={
                        "detail": [
                            {
                                "type": "extra_forbidden",
                                "loc": ["body", "course_id"],
                                "msg": "Extra inputs are not permitted",
                                "input": "c1",
                            }
                        ]
                    },
                )
            },
            ["goal", "preview", "half", "--course-id", "c1"],
        ),
        (
            {"GET /sessions": _page(_session("s-old", "2026-11-20T07:00:00+00:00"), _session("s-older", "2026-05-01T07:00:00+00:00"))},
            ["course", "add", "--run", "2026-06-06"],
        ),
    ):
        api, result = _invoke(install_mock_client, responses, args)
        assert result.exit_code == 1, (args, result.output)
        assert OLDER_API in result.stderr, (args, result.stderr)
        assert result.stdout == "", (args, result.stdout)
        assert "Traceback" not in result.output



# ---------------------------------------------------------------------------
# course_missing: the goal's course is not in the store
# ---------------------------------------------------------------------------

MISSING_LINE = "Course missing: c1 is not in the store; the projection is flat (runcoach goal course --clear detaches it)"
SET_MISSING_LINE = "course missing: c1 (not in the store; the projection is flat)"


def _missing(course_carried: bool | None = None) -> dict[str, Any]:
    """``FITTED`` (flat, ``target.course`` null) on a goal whose ``course_id`` c1 has no stored course."""
    body = _contract_with(FITTED, course_carried=course_carried)
    body["course_missing"] = "c1"
    return body


def test_goal_shows_the_course_missing_line(install_mock_client) -> None:
    """``runcoach goal`` on a goal whose course is not in the store: line 2 says so and names the way
    to detach it; the flat projection's lines follow unchanged. A null ``course_missing`` adds no line."""
    api, result = _invoke(install_mock_client, {"GET /goal": httpx.Response(200, json=_missing())}, ["goal"])
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [HEAD, MISSING_LINE, *FITTED_LINES]

    absent = _contract_with(FITTED)
    absent["course_missing"] = None
    api, result = _invoke(install_mock_client, {"GET /goal": httpx.Response(200, json=absent)}, ["goal"])
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [HEAD, *FITTED_LINES]


def test_goal_set_prints_course_missing_not_none(install_mock_client) -> None:
    """``goal set`` re-setting the same race on a goal whose course is not in the store: the API keeps
    the link (``course_carried`` true, ``course_missing`` c1) and the last line names it as missing,
    never "course kept: None"."""
    before = httpx.Response(200, json=_missing())
    after = httpx.Response(200, json=_missing(course_carried=True))
    api, result = _invoke(
        install_mock_client,
        {"GET /goal": before, "PUT /goal": after},
        ["goal", "set", "half", "--date", "2027-04-11", "--time", "1:31:40"],
    )
    assert result.exit_code == 0, result.output
    assert api.calls == ["GET /goal", "PUT /goal"]
    assert result.stdout.splitlines() == [HEAD, MISSING_LINE, *FITTED_LINES, SET_MISSING_LINE]
    assert "course kept" not in result.stdout and "None" not in result.stdout


def test_an_older_body_without_course_missing_prints(install_mock_client) -> None:
    """A body from an API before ``course_missing`` (no key at all) prints as before: on ``goal``,
    and on ``goal set`` whether the course was kept or dropped."""
    older = _contract_with(_on_course(_course()))
    assert "course_missing" not in older
    api, result = _invoke(install_mock_client, {"GET /goal": httpx.Response(200, json=older)}, ["goal"])
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == C1_GOAL_LINES

    kept = _contract_with(_on_course(_course()), course_carried=True)
    api, result = _invoke(
        install_mock_client,
        {"GET /goal": httpx.Response(200, json=older), "PUT /goal": httpx.Response(200, json=kept)},
        ["goal", "set", "half", "--date", "2027-04-11", "--time", "1:31:40"],
    )
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [*C1_GOAL_LINES, "course kept: C1"]

    dropped = _contract_with(FITTED, course_carried=False)
    api, result = _invoke(
        install_mock_client,
        {"GET /goal": httpx.Response(200, json=older), "PUT /goal": httpx.Response(200, json=dropped)},
        ["goal", "set", "half", "--date", "2027-05-02"],
    )
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [HEAD, *FITTED_LINES, "course dropped: C1 (a different race)"]


def test_goal_set_help_has_no_rst_backticks() -> None:
    """``runcoach goal set --help`` prints its docstring without RST double backticks."""
    result = runner.invoke(app, ["goal", "set", "--help"])
    assert result.exit_code == 0, result.output
    assert "course_carried" in result.output
    assert "``" not in result.output
