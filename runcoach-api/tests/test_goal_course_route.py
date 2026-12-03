"""The goal on a course: ``PUT`` and ``DELETE /goal/course``, ``course_id`` on ``POST /goal/preview``,
``PaceTarget.course``, the course carried over by a ``PUT /goal`` re-set, and the 409
``goal_changed`` (F042 AC4 and AC5 as served, AC6; reference sections 3, 4 and 5).

Races are F032 reference section 8's E2, stored by ``support/goal_seed.py``'s helpers (flat
constant-speed runs, tagged through ``PUT /race-tags``, a saved load each). Courses are the F042
reference section 6 profiles written as GPX files in the layout the reference states (points along
longitude 0 at ``lat = s / 111195.0797`` degrees, 9 decimals; ``support/course_oracle.py`` builds
the points and imports nothing from ``runcoach``) and posted to ``POST /courses``. The expected
times are typed in from reference section 6, which printed them from the discuss-time oracle in
the Shipyard data dir (times to 1e-3 s). AC5's courses with a chosen ``hill_ratio`` (1.01 and
0.99 over a marathon) are stored directly with ``db.insert_course``, since a GPX profile cannot hit
a ratio exactly.

The 409 tests seed the race through the write seam: ``db.read_active_goal`` is wrapped so that,
after the route's snapshot reads the active row, a second connection commits a new goal, and the
route's own ``BEGIN IMMEDIATE`` write then finds the active row moved.

The clock is frozen through ``main._utcnow``; every request runs under the autouse isolated store.
"""

from __future__ import annotations

import importlib.util
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from runcoach_api import db as db_module
from runcoach_api import main as main_module
from runcoach_api.main import app

HERE = Path(__file__).parent
CONTRACT = HERE.parents[1] / "contracts" / "openapi.yaml"


def _load_by_path(name: str, path: Path):
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)  # type: ignore[union-attr]
    return module


seed = _load_by_path("goal_seed", HERE / "support" / "goal_seed.py")
oracle = _load_by_path("course_oracle", HERE / "support" / "course_oracle.py")
contract_validate = _load_by_path("contract_validate", HERE / "support" / "contract_validate.py")
contract_walk = _load_by_path("contract_walk", HERE / "support" / "contract_walk.py")

NOW: datetime = seed.NOW
TODAY: str = seed.TODAY
HALF: float = seed.HALF_M
MARATHON: float = seed.MARATHON_M
E2 = seed.E2
TIME = 1e-3
FRACTION = 1e-6

# F042 reference section 6 (E2's races; a half is 5542.806803 s flat).
FLAT_HALF = 5542.806803
C1 = {
    "d_eq": 21137.655143,
    "time": 5554.031214,
    "low": 5523.954794,
    "high": 5584.271391,
    "halfwidth": 0.005445,
    "pace": 263.255420,
    "hills_add_s": 11.224411,
    "hills_add_fraction": 0.002025,
}
TIMES = {"C2": 5554.025596, "C5": 5554.017131, "C8": 5612.269404, "C9": 5247.402075}
HILLS_ADD = {"C8": 69.462601, "C9": -295.404728}
PROFILES = {
    "C1": lambda: oracle.hill(HALF),
    "C2": lambda: oracle.hill(20850.0),
    "C3": lambda: oracle.hill(HALF, 100.0),
    "C4": lambda: oracle.hill(20000.0),
    "C5": lambda: oracle.hill(20042.625),
    "C6": lambda: oracle.hill(20040.515),
    "C7": lambda: ([0.0, HALF], [0.0, 0.0]),
    "C8": oracle.wall,
    "C9": oracle.net_downhill,
}
COURSE_FIELDS = {
    "course_id",
    "name",
    "source",
    "length_m",
    "stretch",
    "climb_m",
    "descent_m",
    "net_elevation_m",
    "hill_ratio",
    "d_eq_m",
    "interpolated_fraction",
    "clamped_fraction",
    "hills_add_s",
    "hills_add_fraction",
}
F032_ASSUMPTIONS = [
    "flat_course",
    "still_air",
    "cool_conditions",
    "no_economy_adjustment",
    "no_durability_adjustment",
    "projected_for_today_not_race_day",
    "watch_timer_time",
]
COURSE_ASSUMPTIONS = ["hills_by_grade_only", *F032_ASSUMPTIONS[1:]]


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main_module, "_utcnow", lambda: NOW)


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _gpx(label: str) -> bytes:
    s, e = PROFILES[label]()
    points = oracle.points(s, e)
    body = "".join(f'<trkpt lat="{lat:.9f}" lon="{lon:.9f}"><ele>{ele!r}</ele></trkpt>' for lat, lon, ele in points)
    return (
        '<?xml version="1.0" encoding="UTF-8"?><gpx version="1.1" creator="t" '
        f'xmlns="http://www.topografix.com/GPX/1/1"><metadata><name>{label}</name></metadata>'
        f"<trk><trkseg>{body}</trkseg></trk></gpx>"
    ).encode()


def _course(client: TestClient, label: str) -> dict:
    response = client.post("/courses", files={"file": (f"{label}.gpx", _gpx(label), "application/gpx+xml")})
    assert response.status_code == 201, response.text
    return response.json()


def _stored_course(*, hill_ratio: float, length_m: float, name: str) -> str:
    conn = db_module.get_connection()
    try:
        course, created = db_module.insert_course(
            conn,
            {
                "name": name,
                "source": "gpx",
                "source_session_id": None,
                "sha256": name,
                "length_m": length_m,
                "climb_m": 0.0,
                "descent_m": 0.0,
                "net_elevation_m": 0.0,
                "hill_ratio": hill_ratio,
                "interpolated_fraction": 0.0,
                "clamped_fraction": 0.0,
                "profile": None,
                "created_at": NOW.isoformat(),
            },
        )
    finally:
        conn.close()
    assert created
    return course["id"]


def _put_goal(client: TestClient, distance_m: float = HALF, *, race_date: str = TODAY, target: float | None = None):
    response = client.put("/goal", json=seed._goal(distance_m, race_date=race_date, target_time_s=target))
    assert response.status_code == 200, response.text
    return response.json()


def _attach(client: TestClient, course_id: str) -> dict:
    response = client.put("/goal/course", json={"course_id": course_id})
    assert response.status_code == 200, response.text
    return response.json()


def _get(client: TestClient) -> dict:
    response = client.get("/goal")
    assert response.status_code == 200, response.text
    return response.json()


def _preview(client: TestClient, distance_m: float = HALF, course_id: str | None = None) -> dict:
    body = seed._goal(distance_m)
    if course_id is not None:
        body["course_id"] = course_id
    return seed._preview(client, body)


def _goal_rows() -> list[dict]:
    conn = db_module.get_connection()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM goals ORDER BY id").fetchall()]
    finally:
        conn.close()


def _figures(target: dict) -> dict:
    return {
        "time": target["projected_time_s"]["value"],
        "low": target["projected_time_s"]["interval"]["low"],
        "high": target["projected_time_s"]["interval"]["high"],
        "halfwidth": target["halfwidth"],
        "pace": target["avg_pace_s_per_km"]["value"],
        "hills_add_s": target["course"]["hills_add_s"],
        "hills_add_fraction": target["course"]["hills_add_fraction"],
        "d_eq": target["course"]["d_eq_m"],
    }


def _interloper(monkeypatch: pytest.MonkeyPatch) -> None:
    """After the route's snapshot reads the active goal, a second connection commits a new one."""
    real = db_module.read_active_goal
    fired: list[bool] = []

    def read_then_supersede(conn):
        row = real(conn)
        if not fired:
            fired.append(True)
            other = db_module.get_connection()
            try:
                db_module.write_goal(
                    other, name="interloper", race_date=TODAY, distance_m=10000.0, target_time_s=None, now=NOW.isoformat()
                )
            finally:
                other.close()
        return row

    monkeypatch.setattr(db_module, "read_active_goal", read_then_supersede)


# ---------------------------------------------------------------------------
# AC4: the projection on a course
# ---------------------------------------------------------------------------


def test_c1_on_get_goal_and_preview(client: TestClient) -> None:
    """E2 and C1 attached to a half: ``GET /goal`` and a preview with ``course_id`` serve C1's time,
    both interval ends, the halfwidth, the pace over 21097.5 m, ``hills_add_s`` and its fraction
    (times to 1e-3 s). Reading the line at ``D`` and multiplying by the ratio would serve 5553.356 s."""
    seed._races(client, *E2)
    course = _course(client, "C1")
    _put_goal(client)
    attached = _attach(client, course["id"])
    served = _get(client)
    previewed = _preview(client, course_id=course["id"])
    for label, target in (("attach", attached["target"]), ("GET /goal", served["target"]), ("preview", previewed)):
        got = _figures(target)
        print(f"  {label}: {got}")
        for key in ("time", "low", "high", "hills_add_s"):
            assert got[key] == pytest.approx(C1[key], abs=TIME), (label, key)
        for key in ("halfwidth", "hills_add_fraction"):
            assert got[key] == pytest.approx(C1[key], abs=FRACTION), (label, key)
        assert got["pace"] == pytest.approx(C1["pace"], abs=TIME), label
        assert got["pace"] == pytest.approx(got["time"] / (HALF / 1000), rel=1e-12), label
        assert got["d_eq"] == pytest.approx(C1["d_eq"], abs=TIME), label
        assert abs(got["time"] - FLAT_HALF * course["hill_ratio"]) > 0.5, label
    assert served["target"] == attached["target"]
    assert {k: v for k, v in previewed.items() if k != "race"} == {
        k: v for k, v in served["target"].items() if k != "race"
    }


def test_c1_closest_race_scales_to_d_eq(client: TestClient) -> None:
    """Below F029's bar (one race), the closest race to ``ln(D)`` is scaled by 1.06 to ``D_eq``,
    not to ``D``."""
    [(start, distance, time_s)] = seed.ONE_RACE
    seed._races(client, (start, distance, time_s))
    course = _course(client, "C1")
    target = _preview(client, course_id=course["id"])
    d_eq = course["hill_ratio"] * HALF
    expected = time_s * (d_eq / distance) ** 1.06
    print(f"  route {target['route']}, served {target['projected_time_s']['value']!r}, expected {expected!r}")
    assert target["route"] == "closest_race"
    assert target["projected_time_s"]["value"] == pytest.approx(expected, rel=1e-12)
    assert abs(target["projected_time_s"]["value"] - time_s * (HALF / distance) ** 1.06) > 1.0


def test_closest_race_on_a_course_hills_only_add_time(client: TestClient) -> None:
    """Below F029's bar with two races (15 km in 3600 s, 30 km in 6900 s) and a half on a course of
    ``hill_ratio`` 1.01: the 15 km race, closest to ``ln(D)``, is scaled to ``D_eq``, and
    ``hills_add_s`` is not negative. Chosen by ``ln(D_eq)``, the 30 km race would serve 4801.4 s
    against the flat 5168.1 s, a hills figure of -6:07."""
    sept = [datetime(2026, 9, d, 7, 0, tzinfo=UTC) for d in (13, 20)]
    seed._races(client, (sept[0], 15000.0, 3600.0), (sept[1], 30000.0, 6900.0))
    hilly = _stored_course(hill_ratio=1.01, length_m=HALF, name="hilly half")
    on_course = _preview(client, course_id=hilly)
    flat = _preview(client)
    expected = 3600.0 * (1.01 * HALF / 15000.0) ** 1.06
    served = on_course["projected_time_s"]["value"]
    print(f"  route {on_course['route']}, served {served!r}, expected {expected!r}, course {on_course['course']}")
    assert on_course["route"] == flat["route"] == "closest_race"
    assert served == pytest.approx(expected, rel=1e-9)
    assert on_course["course"]["hills_add_s"] >= 0
    assert on_course["course"]["hills_add_s"] == pytest.approx(served - flat["projected_time_s"]["value"], rel=1e-12)


def test_c2_c5_c8_c9_times(client: TestClient) -> None:
    """C2, C5 (exactly 5 % short), C8 (a wall) and C9 (net downhill) previewed on a half serve
    reference section 6's times; C8's and C9's hills add their printed seconds."""
    seed._races(client, *E2)
    for label, expected in TIMES.items():
        course = _course(client, label)
        target = _preview(client, course_id=course["id"])
        time_s = target["projected_time_s"]["value"]
        print(f"  {label}: L {course['length_m']!r} r {course['hill_ratio']!r} time {time_s!r}")
        assert time_s == pytest.approx(expected, abs=TIME), label
        if label in HILLS_ADD:
            assert target["course"]["hills_add_s"] == pytest.approx(HILLS_ADD[label], abs=TIME), label


def test_c4_c6_length_mismatch_on_attach_and_preview(client: TestClient) -> None:
    """C4 (-5.2 %) and C6 (-5.01 %) are 422 ``course_length_mismatch`` naming both lengths, on attach
    and on preview; nothing is stored on the goal."""
    seed._races(client, *E2)
    _put_goal(client)
    for label in ("C4", "C6"):
        course = _course(client, label)
        attach = client.put("/goal/course", json={"course_id": course["id"]})
        preview = client.post("/goal/preview", json={**seed._goal(HALF), "course_id": course["id"]})
        for name, response in (("attach", attach), ("preview", preview)):
            print(f"  {label} {name}: {response.status_code} {response.text}")
            assert response.status_code == 422, (label, name)
            detail = response.json()["detail"]
            assert detail["code"] == "course_length_mismatch"
            assert detail["length_m"] == course["length_m"] and detail["distance_m"] == HALF
            assert f"{course['length_m']:.1f}" in detail["message"] and f"{HALF:.1f}" in detail["message"]
    assert [row["course_id"] for row in _goal_rows()] == [None]


def test_c5_exact_length_on_the_5_percent_edge_is_accepted(client: TestClient) -> None:
    """A course stored with C5's exact length 20042.625 m against the half's 21097.5 m is 5 % short
    by construction, but ``abs(L / D - 1)`` computes as 0.050000000000000044 in floating point: the
    check's 1e-9 slack is what accepts it. Attach and preview are both 200. (C5 sent as GPX stores
    a length a hair inside the edge, so it cannot pin the slack.)"""
    seed._races(client, *E2)
    _put_goal(client)
    edge = 20042.625
    print(f"  abs(L / D - 1) = {abs(edge / HALF - 1)!r}")
    assert abs(edge / HALF - 1) > 0.05  # on the edge only within the slack
    course_id = _stored_course(hill_ratio=1.0, length_m=edge, name="C5 exact")
    attach = client.put("/goal/course", json={"course_id": course_id})
    preview = client.post("/goal/preview", json={**seed._goal(HALF), "course_id": course_id})
    for name, response in (("attach", attach), ("preview", preview)):
        print(f"  {name}: {response.status_code}")
        assert response.status_code == 200, (name, response.text)
    assert attach.json()["target"]["course"]["length_m"] == edge
    assert preview.json()["course"]["length_m"] == edge


def test_a_course_just_past_the_5_percent_slack_is_refused(client: TestClient) -> None:
    """The 1e-9 slack is small: a course 5 % short by a further relative 1e-6 (inside a 1e-3 slack,
    far outside 1e-9) is 422 ``course_length_mismatch`` on attach and on preview."""
    seed._races(client, *E2)
    _put_goal(client)
    length = HALF * (1 - 0.05 * (1 + 1e-6))
    print(f"  abs(L / D - 1) = {abs(length / HALF - 1)!r}")
    course_id = _stored_course(hill_ratio=1.0, length_m=length, name="just past 5 %")
    attach = client.put("/goal/course", json={"course_id": course_id})
    preview = client.post("/goal/preview", json={**seed._goal(HALF), "course_id": course_id})
    for name, response in (("attach", attach), ("preview", preview)):
        print(f"  {name}: {response.status_code} {response.text[:120]}")
        assert response.status_code == 422, (name, response.text)
        assert response.json()["detail"]["code"] == "course_length_mismatch"
    assert [row["course_id"] for row in _goal_rows()] == [None]


def test_a_course_more_than_5_percent_long_is_refused(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The refusal is two-sided: a course 5.2 % longer than the race (C4's margin, the other way) is
    422 ``course_length_mismatch`` naming both lengths on attach and on preview; 4.9 % long is 200."""
    seed._races(client, *E2)
    _put_goal(client)
    length = HALF * 1.052
    course_id = _stored_course(hill_ratio=1.0, length_m=length, name="5.2 % long")
    attach = client.put("/goal/course", json={"course_id": course_id})
    preview = client.post("/goal/preview", json={**seed._goal(HALF), "course_id": course_id})
    for name, response in (("attach", attach), ("preview", preview)):
        print(f"  {name}: {response.status_code} {response.text[:120]}")
        assert response.status_code == 422, (name, response.text)
        detail = response.json()["detail"]
        assert detail["code"] == "course_length_mismatch"
        assert detail["length_m"] == length and detail["distance_m"] == HALF
    within = _stored_course(hill_ratio=1.0, length_m=HALF * 1.049, name="4.9 % long")
    attach = client.put("/goal/course", json={"course_id": within})
    preview = client.post("/goal/preview", json={**seed._goal(HALF), "course_id": within})
    for name, response in (("attach", attach), ("preview", preview)):
        assert response.status_code == 200, (name, response.text)
    # The routes read metrics.course's constant: widening it there accepts the 5.2 % course.
    monkeypatch.setattr(main_module.course_profile, "MAX_LENGTH_MISMATCH", 0.06)
    widened = client.post("/goal/preview", json={**seed._goal(HALF), "course_id": course_id})
    assert widened.status_code == 200, widened.text


def test_c7_serves_the_flat_projection(client: TestClient) -> None:
    """C7 (flat, two points 21097.5 m apart): ratio 1, so the projection is the flat one to the last
    figure, ``hills_add_s`` 0, the course served beside it."""
    seed._races(client, *E2)
    course = _course(client, "C7")
    flat = _preview(client)
    on_c7 = _preview(client, course_id=course["id"])
    print(f"  C7 r {course['hill_ratio']!r}: {on_c7['projected_time_s']} hills add {on_c7['course']['hills_add_s']}")
    assert on_c7["projected_time_s"]["value"] == pytest.approx(FLAT_HALF, abs=TIME)
    for field in ("projected_time_s", "avg_pace_s_per_km", "halfwidth", "confidence", "leave_one_out", "route"):
        assert on_c7[field] == flat[field], field
    assert on_c7["course"]["hills_add_s"] == 0.0 and on_c7["course"]["hills_add_fraction"] == 0.0


def test_c3_range_equals_c1(client: TestClient) -> None:
    """C3 (C1 with points every 100 m, interpolated share 1) serves the same range as C1: no width is
    added for interpolated points, and the label is the same."""
    seed._races(client, *E2)
    c1 = _preview(client, course_id=_course(client, "C1")["id"])
    c3 = _preview(client, course_id=_course(client, "C3")["id"])
    print(f"  C1 halfwidth {c1['halfwidth']!r} C3 {c3['halfwidth']!r}; C3 interpolated {c3['course']['interpolated_fraction']}")
    assert c3["course"]["interpolated_fraction"] == 1.0 and c1["course"]["interpolated_fraction"] == 0.0
    assert c3["halfwidth"] == pytest.approx(c1["halfwidth"], abs=1e-9)
    for end in ("low", "high"):
        assert c3["projected_time_s"]["interval"][end] == pytest.approx(c1["projected_time_s"]["interval"][end], abs=TIME)
    assert c3["confidence"] == c1["confidence"] | {"uncertainty": c3["confidence"]["uncertainty"]}
    assert c3["confidence"]["uncertainty"] == pytest.approx(c1["confidence"]["uncertainty"], abs=1e-9)


# ---------------------------------------------------------------------------
# AC5: the label reads the right distance
# ---------------------------------------------------------------------------


def _riegel(distance: float) -> float:
    return 1200.0 * (distance / 5000.0) ** 1.06


def test_marathon_course_label_reads_both_distances(client: TestClient) -> None:
    """A marathon on a course with ``hill_ratio`` 1.01: ``outside_calibrated_range`` is not raised
    (``D`` is 42195 m, ``D_eq`` 42616.95 m). With the longest race 28250 m (1.5 x 28250 = 42375 m),
    ``D`` is under the bar and ``D_eq`` over it: ``beyond_longest_race`` and ``low``; flat, neither.
    The reverse (ratio 0.99 with the longest race 28000 m, so ``D`` 42195 m is over 42000 m and
    ``D_eq`` 41773.05 m under it) does not raise it."""
    sept = [datetime(2026, 9, d, 7, 0, tzinfo=UTC) for d in (6, 13, 20)]
    seed._races(client, (sept[0], 5000.0, 1200.0), (sept[1], 10000.0, _riegel(10000.0)), (sept[2], 28250.0, _riegel(28250.0)))
    hilly = _stored_course(hill_ratio=1.01, length_m=MARATHON, name="hilly marathon")
    on_course = _preview(client, MARATHON, course_id=hilly)
    flat = _preview(client, MARATHON)
    print(f"  r 1.01: {on_course['confidence']}; flat: {flat['confidence']}")
    assert "outside_calibrated_range" not in on_course["confidence"]["reasons"]
    assert "beyond_longest_race" in on_course["confidence"]["reasons"]
    assert on_course["confidence"]["label"] == "low"
    assert "beyond_longest_race" not in flat["confidence"]["reasons"]
    assert flat["confidence"]["label"] != "low"
    assert on_course["course"]["d_eq_m"] == pytest.approx(1.01 * MARATHON, rel=1e-12)


def test_downhill_marathon_does_not_raise_beyond_longest(client: TestClient) -> None:
    """The reverse of the case above: ``D`` over the bar, ``D_eq`` under it, no reason raised."""
    sept = [datetime(2026, 9, d, 7, 0, tzinfo=UTC) for d in (6, 13, 20)]
    seed._races(client, (sept[0], 5000.0, 1200.0), (sept[1], 10000.0, _riegel(10000.0)), (sept[2], 28000.0, _riegel(28000.0)))
    downhill = _stored_course(hill_ratio=0.99, length_m=MARATHON, name="downhill marathon")
    on_course = _preview(client, MARATHON, course_id=downhill)
    flat = _preview(client, MARATHON)
    print(f"  r 0.99: {on_course['confidence']}; flat: {flat['confidence']}")
    assert "beyond_longest_race" in flat["confidence"]["reasons"]
    assert "beyond_longest_race" not in on_course["confidence"]["reasons"]


# ---------------------------------------------------------------------------
# AC6: attach, detach, carry over
# ---------------------------------------------------------------------------


def test_attach_serves_every_course_field(client: TestClient) -> None:
    """C2 attached: ``target.course`` holds every field of reference section 5, the course's own
    figures, ``stretch = D / L - 1``, ``d_eq_m = r * D`` and what the hills add against the
    projection at ``D`` with no course; ``course_carried`` is null outside a re-set."""
    seed._races(client, *E2)
    course = _course(client, "C2")
    _put_goal(client)
    attached = _attach(client, course["id"])
    flat = _preview(client)["projected_time_s"]["value"]
    served = attached["target"]["course"]
    print(f"  {served}")
    assert set(served) == COURSE_FIELDS
    assert served["course_id"] == course["id"] and served["name"] == "C2" and served["source"] == "gpx"
    for field in ("length_m", "climb_m", "descent_m", "net_elevation_m", "hill_ratio", "interpolated_fraction", "clamped_fraction"):
        assert served[field] == course[field], field
    assert served["stretch"] == pytest.approx(HALF / course["length_m"] - 1, rel=1e-12)
    assert served["stretch"] == pytest.approx(0.011870, abs=FRACTION)
    assert served["d_eq_m"] == pytest.approx(course["hill_ratio"] * HALF, rel=1e-12)
    time_s = attached["target"]["projected_time_s"]["value"]
    assert served["hills_add_s"] == pytest.approx(time_s - flat, abs=1e-9)
    assert served["hills_add_fraction"] == pytest.approx((time_s - flat) / flat, abs=1e-12)
    assert attached["course_carried"] is None and _get(client)["course_carried"] is None
    assert [row["course_id"] for row in _goal_rows()] == [course["id"]]


def test_assumptions_lead_with_hills_by_grade_only(client: TestClient) -> None:
    """With a course, ``assumptions`` starts ``hills_by_grade_only``, ``flat_course`` is gone and the
    rest of F032's list follows in order, on attach, ``GET /goal`` and preview."""
    seed._races(client, *E2)
    course = _course(client, "C1")
    _put_goal(client)
    attached = _attach(client, course["id"])
    for label, target in (("attach", attached["target"]), ("get", _get(client)["target"]), ("preview", _preview(client, course_id=course["id"]))):
        print(f"  {label}: {target['assumptions']}")
        assert target["assumptions"] == COURSE_ASSUMPTIONS
        assert "flat_course" not in target["assumptions"]


def test_detach_restores_f032_assumptions(client: TestClient) -> None:
    """``DELETE /goal/course`` is 200 with the ``GoalContract``: no course, F032's assumptions, the
    flat projection, and the row's ``course_id`` cleared in place (no new row)."""
    seed._races(client, *E2)
    course = _course(client, "C1")
    goal = _put_goal(client)
    _attach(client, course["id"])
    response = client.delete("/goal/course")
    print(f"  {response.status_code}")
    assert response.status_code == 200, response.text
    detached = response.json()
    assert detached["id"] == goal["id"]
    assert detached["target"]["course"] is None
    assert detached["target"]["assumptions"] == F032_ASSUMPTIONS
    assert detached["target"]["projected_time_s"]["value"] == pytest.approx(FLAT_HALF, abs=TIME)
    assert detached["target"] == goal["target"]
    assert _get(client) == detached
    rows = _goal_rows()
    assert len(rows) == 1 and rows[0]["course_id"] is None


def test_completed_goal_accepts_a_course(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """A goal whose race date has passed is ``completed`` and still accepts a course."""
    seed._races(client, *E2)
    course = _course(client, "C1")
    _put_goal(client)
    monkeypatch.setattr(main_module, "_utcnow", lambda: NOW + timedelta(days=2))
    attached = _attach(client, course["id"])
    print(f"  status {attached['status']}, course {attached['target']['course']['course_id']}")
    assert attached["status"] == "completed"
    assert attached["target"]["course"]["course_id"] == course["id"]
    assert _goal_rows()[0]["course_id"] == course["id"]


def test_no_goal_404_and_unknown_course_404(client: TestClient) -> None:
    """No goal: ``PUT`` and ``DELETE /goal/course`` are 404 ``no_goal``, a stored course or not. With a
    goal, an unknown course is 404 ``course_not_found`` on attach and on preview; nothing is stored."""
    seed._races(client, *E2)
    course = _course(client, "C1")
    for response in (client.put("/goal/course", json={"course_id": course["id"]}), client.delete("/goal/course")):
        print(f"  no goal: {response.status_code} {response.text}")
        assert response.status_code == 404 and response.json() == {"detail": "no_goal"}
    assert _goal_rows() == []
    _put_goal(client)
    unknown = client.put("/goal/course", json={"course_id": "no-such-course"})
    preview = client.post("/goal/preview", json={**seed._goal(HALF), "course_id": "no-such-course"})
    for response in (unknown, preview):
        print(f"  unknown course: {response.status_code} {response.text}")
        assert response.status_code == 404 and response.json() == {"detail": "course_not_found"}
    assert [row["course_id"] for row in _goal_rows()] == [None]


def test_reset_same_date_and_distance_keeps_the_course(client: TestClient) -> None:
    """A ``PUT /goal`` re-set with the same date and distance (only the goal time changed) keeps the
    course: ``course_carried`` true, the projection on the course, the new row pointing at it."""
    seed._races(client, *E2)
    course = _course(client, "C1")
    _put_goal(client)
    _attach(client, course["id"])
    reset = _put_goal(client, target=5500.0)
    print(f"  carried {reset['course_carried']}, time {reset['target']['projected_time_s']['value']!r}")
    assert reset["course_carried"] is True
    assert reset["target"]["course"]["course_id"] == course["id"]
    assert reset["target"]["projected_time_s"]["value"] == pytest.approx(C1["time"], abs=TIME)
    assert reset["target"]["assumptions"] == COURSE_ASSUMPTIONS
    rows = _goal_rows()
    assert [row["course_id"] for row in rows] == [course["id"], course["id"]]
    assert rows[0]["superseded_at"] is not None and rows[1]["superseded_at"] is None
    assert _get(client)["course_carried"] is None


def test_reset_new_date_or_distance_drops_the_course(client: TestClient) -> None:
    """A re-set with a different date, or a different distance, drops the course: ``course_carried``
    false, the flat projection, the new row without a course."""
    seed._races(client, *E2)
    course = _course(client, "C1")
    later = (NOW + timedelta(days=30)).date().isoformat()
    for change in ({"race_date": later}, {"distance_m": 21000.0}):
        _put_goal(client)
        _attach(client, course["id"])
        reset = _put_goal(client, **change)
        print(f"  {change}: carried {reset['course_carried']}, course {reset['target']['course']}")
        assert reset["course_carried"] is False
        assert reset["target"]["course"] is None
        assert reset["target"]["assumptions"] == F032_ASSUMPTIONS
        assert _goal_rows()[-1]["course_id"] is None
    flat = _put_goal(client, race_date=later)
    assert flat["target"]["projected_time_s"]["value"] == pytest.approx(FLAT_HALF, abs=TIME)


def test_reset_without_course_is_null(client: TestClient) -> None:
    """With no course on the old goal, or no old goal at all, ``course_carried`` is null."""
    seed._races(client, *E2)
    first = _put_goal(client)
    second = _put_goal(client, target=5500.0)
    print(f"  first {first['course_carried']}, second {second['course_carried']}")
    assert first["course_carried"] is None and second["course_carried"] is None
    assert second["target"]["course"] is None


def test_goal_changed_409_on_put_goal(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """When the active row changes between the snapshot and the write, ``PUT /goal`` is 409
    ``goal_changed`` and stores nothing: only the first goal and the interloper's are in the table."""
    seed._races(client, *E2)
    course = _course(client, "C1")
    _put_goal(client)
    _attach(client, course["id"])
    _interloper(monkeypatch)
    response = client.put("/goal", json=seed._goal(HALF, race_date=TODAY, target_time_s=5500.0))
    rows = _goal_rows()
    print(f"  {response.status_code} {response.text}; rows {[(r['id'], r['name'], r['course_id']) for r in rows]}")
    assert response.status_code == 409 and response.json() == {"detail": "goal_changed"}
    assert [(row["name"], row["target_time_s"]) for row in rows] == [(None, None), ("interloper", None)]
    assert rows[1]["course_id"] is None


def test_goal_changed_409_on_put_goal_course(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The same race on ``PUT /goal/course``: 409 ``goal_changed`` and no row carries the course."""
    seed._races(client, *E2)
    course = _course(client, "C1")
    _put_goal(client)
    _interloper(monkeypatch)
    response = client.put("/goal/course", json={"course_id": course["id"]})
    rows = _goal_rows()
    print(f"  {response.status_code} {response.text}; rows {[(r['id'], r['name'], r['course_id']) for r in rows]}")
    assert response.status_code == 409 and response.json() == {"detail": "goal_changed"}
    assert [row["course_id"] for row in rows] == [None, None]


def test_goal_changed_409_on_delete_goal_course(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """And on ``DELETE /goal/course``: 409 ``goal_changed``, the course left on the superseded row."""
    seed._races(client, *E2)
    course = _course(client, "C1")
    _put_goal(client)
    _attach(client, course["id"])
    _interloper(monkeypatch)
    response = client.delete("/goal/course")
    print(f"  {response.status_code} {response.text}")
    assert response.status_code == 409 and response.json() == {"detail": "goal_changed"}
    assert [row["course_id"] for row in _goal_rows()] == [course["id"], None]


def _course_changed_meanwhile(monkeypatch: pytest.MonkeyPatch, course_id: str | None) -> None:
    """After the route's snapshot reads the active goal, a second connection sets that same row's
    ``course_id`` in place (what ``PUT`` or ``DELETE /goal/course`` does): the row id is unchanged."""
    real = db_module.read_active_goal
    fired: list[bool] = []

    def read_then_set_course(conn):
        row = real(conn)
        if not fired:
            fired.append(True)
            other = db_module.get_connection()
            try:
                db_module.set_goal_course(other, row["id"], course_id)
            finally:
                other.close()
        return row

    monkeypatch.setattr(db_module, "read_active_goal", read_then_set_course)


def test_course_detached_meanwhile_is_409(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The snapshot reads the active goal with C1 attached; the course is detached on that row before
    the write. ``PUT /goal`` (same date and distance, so the snapshot decided to carry C1) is 409
    ``goal_changed`` and stores nothing: no new row carries the course just detached."""
    seed._races(client, *E2)
    course = _course(client, "C1")
    _put_goal(client)
    _attach(client, course["id"])
    _course_changed_meanwhile(monkeypatch, None)
    response = client.put("/goal", json=seed._goal(HALF, race_date=TODAY, target_time_s=5500.0))
    rows = _goal_rows()
    print(f"  {response.status_code} {response.text}; rows {[(r['id'], r['superseded_at'], r['course_id']) for r in rows]}")
    assert response.status_code == 409 and response.json() == {"detail": "goal_changed"}
    assert [(row["superseded_at"], row["course_id"]) for row in rows] == [(None, None)]


def test_course_attached_meanwhile_is_409(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The snapshot reads the active goal with no course; C1 is attached on that row before the
    write. ``PUT /goal`` is 409 ``goal_changed`` and stores nothing: the course just attached is not
    dropped by a re-set reported as having had none."""
    seed._races(client, *E2)
    course = _course(client, "C1")
    _put_goal(client)
    _course_changed_meanwhile(monkeypatch, course["id"])
    response = client.put("/goal", json=seed._goal(HALF, race_date=TODAY, target_time_s=5500.0))
    rows = _goal_rows()
    print(f"  {response.status_code} {response.text}; rows {[(r['id'], r['superseded_at'], r['course_id']) for r in rows]}")
    assert response.status_code == 409 and response.json() == {"detail": "goal_changed"}
    assert [(row["superseded_at"], row["course_id"]) for row in rows] == [(None, course["id"])]


def test_first_goal_written_meanwhile_is_409(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The snapshot reads no active goal; a second connection commits a first goal before the write.
    ``PUT /goal`` is 409 ``goal_changed`` and stores nothing: one active row, the other's."""
    seed._races(client, *E2)
    _interloper(monkeypatch)
    response = client.put("/goal", json=seed._goal(HALF, race_date=TODAY, target_time_s=5500.0))
    rows = [(row["name"], row["superseded_at"]) for row in _goal_rows()]
    print(f"  {response.status_code} {response.text[:120]}; rows {rows}")
    assert response.status_code == 409 and response.json() == {"detail": "goal_changed"}
    assert rows == [("interloper", None)]


def test_reads_write_nothing(client: TestClient) -> None:
    """``GET /goal`` with a course attached, ``GET /courses`` and a preview with an existing
    ``course_id`` leave every table's row count and the store's hash unchanged."""
    seed._races(client, *E2)
    course = _course(client, "C1")
    _put_goal(client)
    _attach(client, course["id"])
    before = seed._snapshot()
    _get(client)
    assert client.get("/courses").status_code == 200
    _preview(client, course_id=course["id"])
    after = seed._snapshot()
    print(f"  counts {after[0]}")
    assert after == before


def test_no_course_every_f032_figure_unchanged(client: TestClient) -> None:
    """Without a course: ``course`` null, F032's assumptions, the flat half 5542.806803 s, and the
    goal's target equal to a preview without ``course_id``, as F032 serves it."""
    seed._races(client, *E2)
    goal = _put_goal(client)
    previewed = _preview(client)
    print(f"  {goal['target']['projected_time_s']}")
    assert goal["target"]["course"] is None and previewed["course"] is None
    assert goal["target"]["assumptions"] == F032_ASSUMPTIONS
    assert goal["target"]["projected_time_s"]["value"] == pytest.approx(FLAT_HALF, abs=TIME)
    assert goal["target"] == previewed
    assert goal["course_carried"] is None


def test_goal_on_a_deleted_runs_course_still_served(client: TestClient) -> None:
    """A run taken as a course and attached to the goal; after ``DELETE /sessions/{id}`` of the run,
    ``GET /goal`` serves the same course and the same projected time."""
    seed._races(client, *E2)
    run_id = seed._store(datetime(2026, 10, 4, 7, 0, tzinfo=UTC), HALF, 6000.0, name="Course run")
    seed._plant_every_load()
    added = client.post("/courses/from-run", json={"session_id": run_id})
    assert added.status_code == 201, added.text
    course = added.json()
    _put_goal(client)
    _attach(client, course["id"])
    before = _get(client)
    deleted = client.delete(f"/sessions/{run_id}")
    assert deleted.status_code == 204
    after = _get(client)
    print(f"  course {after['target']['course']}")
    assert after["target"]["course"]["course_id"] == course["id"]
    assert after["target"]["course"]["source"] == "run"
    # The run's own load leaves the chart with it, so only the course and the projection are compared.
    assert after["target"]["course"] == before["target"]["course"]
    assert after["target"]["projected_time_s"] == before["target"]["projected_time_s"]


# ---------------------------------------------------------------------------
# The contract
# ---------------------------------------------------------------------------


def test_goal_course_operations_match_the_contract(client: TestClient) -> None:
    """``PUT`` and ``DELETE /goal/course`` are ``implemented`` and exact to the served document;
    ``setGoal`` and both course operations declare the 409; ``getGoal``'s 404 stays ``no_goal``
    only; ``GoalCourseInput``, ``PaceTargetCourse`` and ``GoalPreviewInput`` walk equal; a live goal
    on a course and a re-set validate against ``GoalContract``."""
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    served = app.openapi()
    for method, operation_id in (("put", "attachGoalCourse"), ("delete", "detachGoalCourse")):
        op = contract["paths"]["/goal/course"][method]
        built = served["paths"]["/goal/course"][method]
        print(f"  {method} /goal/course: {op['x-readiness']} {sorted(op['responses'])} served {sorted(built['responses'])}")
        assert op["x-readiness"] == "implemented"
        assert op["operationId"] == built["operationId"] == operation_id
        assert op["tags"] == built["tags"] == ["Goal"]
        assert {"200", "404", "409"} <= set(op["responses"]) and {"200", "404", "409"} <= set(built["responses"])
    assert "409" in contract["paths"]["/goal"]["put"]["responses"] and "409" in served["paths"]["/goal"]["put"]["responses"]
    not_found = contract["paths"]["/goal"]["get"]["responses"]["404"]
    assert not_found["content"]["application/json"]["schema"]["properties"]["detail"]["enum"] == ["no_goal"]
    visited, compared = contract_walk.walk(contract, served, {"GoalCourseInput", "PaceTargetCourse", "GoalPreviewInput"})
    print(f"  walked {sorted(visited)}: {len(compared)} fields")
    assert {"GoalCourseInput", "PaceTargetCourse"} <= visited
    seed._races(client, *E2)
    course = _course(client, "C1")
    _put_goal(client)
    attached = _attach(client, course["id"])
    reset = _put_goal(client, target=5500.0)
    ref = {"$ref": "#/components/schemas/GoalContract"}
    for label, body in (("attach", attached), ("reset", reset)):
        errors = contract_validate.validate(contract, ref, body)
        print(f"  {label}: {errors or 'valid'}")
        assert errors == []
    broken = dict(attached, target=dict(attached["target"], course=dict(attached["target"]["course"])))
    broken["target"]["course"].pop("d_eq_m")
    assert contract_validate.validate(contract, ref, broken) != []


# ---------------------------------------------------------------------------
# course_missing: a goal whose stored course_id has no courses row
# ---------------------------------------------------------------------------


def _drop_course_row(course_id: str) -> None:
    """Delete the ``courses`` row on a db connection, as a store restored without it would hold."""
    conn = db_module.get_connection()
    try:
        conn.execute("DELETE FROM courses WHERE id=?", (course_id,))
        conn.commit()
    finally:
        conn.close()


def _goal_on_a_missing_course(client: TestClient) -> str:
    seed._races(client, *E2)
    course = _course(client, "C1")
    _put_goal(client)
    _attach(client, course["id"])
    _drop_course_row(course["id"])
    return course["id"]


def test_get_goal_names_a_missing_course(client: TestClient) -> None:
    """The active goal's ``course_id`` has no ``courses`` row: ``GET /goal`` is 200 with
    ``course_missing`` the stored id, ``target.course`` null, ``flat_course`` first, and the projected
    time of the same goal with no course (a preview without ``course_id``)."""
    course_id = _goal_on_a_missing_course(client)
    got = _get(client)
    flat = _preview(client)
    print(f"  missing {got['course_missing']!r}, course {got['target']['course']}, time {got['target']['projected_time_s']}")
    assert got["course_missing"] == course_id
    assert got["target"]["course"] is None
    assert got["target"]["assumptions"][0] == "flat_course"
    assert got["target"]["projected_time_s"] == flat["projected_time_s"]
    assert got["target"]["projected_time_s"]["value"] == pytest.approx(FLAT_HALF, abs=TIME)
    assert [row["course_id"] for row in _goal_rows()] == [course_id]


def test_reset_same_race_keeps_the_missing_link(client: TestClient) -> None:
    """A same-race re-set of that goal keeps the dangling link (ruling 2026-12-03): ``course_carried``
    true, ``course_missing`` the id, and the new row's ``course_id`` the same id."""
    course_id = _goal_on_a_missing_course(client)
    reset = _put_goal(client, target=5500.0)
    rows = _goal_rows()
    print(f"  carried {reset['course_carried']}, missing {reset['course_missing']!r}, rows {[r['course_id'] for r in rows]}")
    assert reset["course_carried"] is True
    assert reset["course_missing"] == course_id
    assert reset["target"]["course"] is None
    assert reset["target"]["assumptions"][0] == "flat_course"
    assert [row["course_id"] for row in rows] == [course_id, course_id]
    assert rows[-1]["superseded_at"] is None
    assert _get(client)["course_missing"] == course_id


def test_reset_new_race_clears_course_missing(client: TestClient) -> None:
    """A re-set of that goal with a new date drops the link: ``course_carried`` false,
    ``course_missing`` null, the new row without a course."""
    _goal_on_a_missing_course(client)
    later = (NOW + timedelta(days=30)).date().isoformat()
    reset = _put_goal(client, race_date=later)
    print(f"  carried {reset['course_carried']}, missing {reset['course_missing']!r}")
    assert reset["course_carried"] is False
    assert reset["course_missing"] is None
    assert _goal_rows()[-1]["course_id"] is None
    assert _get(client)["course_missing"] is None


def test_course_missing_is_null_on_every_other_path(client: TestClient) -> None:
    """With a course present, or none, ``course_missing`` is null on ``GET /goal``, ``PUT /goal``,
    ``PUT /goal/course`` and ``DELETE /goal/course``; detaching a missing course clears it too."""
    seed._races(client, *E2)
    course = _course(client, "C1")
    seen: dict[str, object] = {}
    seen["PUT /goal, no course"] = _put_goal(client)["course_missing"]
    seen["GET /goal, no course"] = _get(client)["course_missing"]
    seen["PUT /goal/course"] = _attach(client, course["id"])["course_missing"]
    seen["GET /goal, present course"] = _get(client)["course_missing"]
    seen["PUT /goal, present course kept"] = _put_goal(client, target=5500.0)["course_missing"]
    response = client.delete("/goal/course")
    assert response.status_code == 200, response.text
    seen["DELETE /goal/course"] = response.json()["course_missing"]
    response = client.delete("/goal/course")
    assert response.status_code == 200, response.text
    seen["DELETE /goal/course, no course"] = response.json()["course_missing"]
    _attach(client, course["id"])
    _drop_course_row(course["id"])
    assert _get(client)["course_missing"] == course["id"]
    response = client.delete("/goal/course")
    assert response.status_code == 200, response.text
    seen["DELETE /goal/course, missing course"] = response.json()["course_missing"]
    seen["GET /goal after the detach"] = _get(client)["course_missing"]
    for label, value in seen.items():
        print(f"  {label}: {value!r}")
    assert all(value is None for value in seen.values()), seen
