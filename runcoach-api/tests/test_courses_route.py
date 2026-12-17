"""The ``/courses`` routes (F042 AC1, AC2 and AC3 as served; reference sections 2.1, 2.2, 5 and 6).

**GPX courses.** Each worked profile of reference section 6 is written as a GPX file in the layout
the reference states: points along longitude 0 at ``lat = s / 111195.0797`` degrees, 9 decimals.
The files vary the reader's paths (GPX 1.1, 1.0 and no namespace; one track, two tracks, two
segments; route points when no track point exists, a route ignored beside a track), and every one is
posted to ``POST /courses``. The served figures are compared with two independent sources: the
figures reference section 6 prints (lengths to 1e-3 m, ratios and fractions to 1e-6; C1 and C3 read
climb 39.800/39.200 and 39.200/39.200 through the GPX layout, athlete 2026-11-30) and
``support/course_oracle.py``, which imports nothing from ``runcoach`` (its import walk is pinned in
``test_course_profile.py``) and is fed the same points the file holds.

**Run courses.** Runs are stored as ``support/goal_seed.py`` stores races: ``db.persist`` with
synthetic 1 Hz records, here with a hill in the altitude and positions along longitude 0. The served
figures are compared with ``GET /sessions/{id}/features`` for the same session, the run path the
reference names: ``hill_ratio = avg_pace / gap_avg_pace``, ``length_m`` the distance, climb and
descent the total ascent and descent, ``clamped_fraction`` the ``grade_clamped_fraction``.

**Refusals.** One file per refused input of AC3, parametrised by name; each is a 422 with its code
(the point's index where one is named), nothing is stored, and the entity's text never comes back.
The size ceiling is lowered for the two 413s: a declared length over it is the middleware's plain
text 413, a chunked body (no declared length) the route's own ``read(MAX_UPLOAD_BYTES + 1)`` guard.

Every test runs under the autouse isolated store, inside ``TestClient(app)`` so the startup's
``init_schema`` has run.
"""

from __future__ import annotations

import copy
import importlib.util
import math
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from runcoach_api import db as db_module
from runcoach_api import main as main_module
from runcoach_api.ingestion.mapping import derive_session_id
from runcoach_api.main import app
from runcoach_api.models import Context, Record, Session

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


oracle = _load_by_path("course_oracle", HERE / "support" / "course_oracle.py")
contract_validate = _load_by_path("contract_validate", HERE / "support" / "contract_validate.py")
contract_walk = _load_by_path("contract_walk", HERE / "support" / "contract_walk.py")
goal_seed = _load_by_path("goal_seed", HERE / "support" / "goal_seed.py")

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)
HALF = oracle.HALF_D
NS = {"1.1": "http://www.topografix.com/GPX/1/1", "1.0": "http://www.topografix.com/GPX/1/0", None: None}
COURSE_FIELDS = {
    "id",
    "name",
    "source",
    "source_session_id",
    "length_m",
    "climb_m",
    "descent_m",
    "net_elevation_m",
    "hill_ratio",
    "interpolated_fraction",
    "clamped_fraction",
    "created_at",
}


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main_module, "_utcnow", lambda: NOW)


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


# ---------------------------------------------------------------------------
# GPX files
# ---------------------------------------------------------------------------


def _pt(tag: str, lat: float, lon: float, ele: float | str | None) -> str:
    inner = "" if ele is None else f"<ele>{ele if isinstance(ele, str) else repr(ele)}</ele>"
    return f'<{tag} lat="{lat:.9f}" lon="{lon:.9f}">{inner}</{tag}>'


def gpx_file(
    points: list[tuple[float, float, float]],
    *,
    version: str | None = "1.1",
    layout: str = "one_track",
    name: str | None = None,
) -> bytes:
    """A GPX file holding ``points`` in document order. ``layout``: ``one_track``; ``two_tracks``
    and ``two_segments`` (split at the middle point); ``route`` (route points only); ``track_and_route``
    (the track, then a two-point route the reader must ignore)."""
    xmlns = "" if NS[version] is None else f' xmlns="{NS[version]}"'
    meta = "" if name is None else f"<metadata><name>{name}</name></metadata>"
    half = len(points) // 2
    if layout == "route":
        body = "<rte>" + "".join(_pt("rtept", *p) for p in points) + "</rte>"
    else:

        def seg(pts):
            return "<trkseg>" + "".join(_pt("trkpt", *p) for p in pts) + "</trkseg>"

        if layout in ("one_track", "track_and_route"):
            body = "<trk>" + seg(points) + "</trk>"
        elif layout == "two_tracks":
            body = "<trk>" + seg(points[:half]) + "</trk><trk>" + seg(points[half:]) + "</trk>"
        elif layout == "two_segments":
            body = "<trk>" + seg(points[:half]) + seg(points[half:]) + "</trk>"
        else:
            raise ValueError(layout)
        if layout == "track_and_route":
            body += "<rte>" + _pt("rtept", 10.0, 10.0, 999.0) + _pt("rtept", 10.5, 10.0, 0.0) + "</rte>"
    return f'<?xml version="1.0" encoding="UTF-8"?><gpx version="1.1" creator="t"{xmlns}>{meta}{body}</gpx>'.encode()


def _post_gpx(client: TestClient, data: bytes, *, filename: str = "course.gpx", name: str | None = None):
    form = {} if name is None else {"name": name}
    return client.post("/courses", files={"file": (filename, data, "application/gpx+xml")}, data=form)


def _course_count() -> int:
    conn = db_module.get_connection()
    try:
        return conn.execute("SELECT COUNT(*) FROM courses").fetchone()[0]
    finally:
        conn.close()


# The worked profiles of reference section 6, each in its own GPX layout, with the figures the
# reference prints (None where it prints none: the oracle alone judges that figure).
FIGURES = ("L", "r", "climb", "descent", "net", "interp", "clamped")


def _printed(*values: float | None) -> dict[str, float | None]:
    return dict(zip(FIGURES, values, strict=True))


#          L        r         climb  descent  net     interp clamped
PROFILES = {
    "C1": (oracle.hill(HALF), "1.1", "one_track", _printed(21097.5, 1.001903, 39.8, 39.2, 0.0, 0.0, 0.0)),
    "C2": (oracle.hill(20850.0), "1.0", "two_tracks", _printed(20850.0, 1.001902, None, None, 0.0, 0.0, 0.0)),
    "C3": (
        oracle.hill(HALF, 100.0),
        None,
        "two_segments",
        _printed(21097.5, 1.001903, 39.2, 39.2, 0.0, 1.0, 0.0),
    ),
    "C7": (([0.0, HALF], [0.0, 0.0]), "1.1", "route", _printed(21097.5, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0)),
    "C8": (
        oracle.wall(),
        "1.1",
        "track_and_route",
        _printed(21097.5, 1.011775, 30.0, 0.0, 30.0, 0.0, 0.001422),
    ),
    "C9": (
        oracle.net_downhill(),
        "1.0",
        "route",
        _printed(21097.5, 0.949824, 0.0, 199.147, -200.0, 0.0, 0.0),
    ),
}
SERVED_AS = {
    "L": "length_m",
    "r": "hill_ratio",
    "climb": "climb_m",
    "descent": "descent_m",
    "net": "net_elevation_m",
    "interp": "interpolated_fraction",
    "clamped": "clamped_fraction",
}
METRES = {"L", "climb", "descent", "net"}


def test_gpx_profiles_match_reference_6(client: TestClient) -> None:
    """C1, C2, C3, C7, C8 and C9 posted as GPX files serve reference section 6's figures (lengths to
    1e-3 m, ratios and fractions to 1e-6) and the oracle's on the same points, each a 201 with
    ``source`` gpx and the file's ``metadata/name``."""
    for label, ((s, e), version, layout, printed) in PROFILES.items():
        points = oracle.points(s, e)
        expected = oracle.from_points(points)
        response = _post_gpx(client, gpx_file(points, version=version, layout=layout, name=f"{label} course"))
        assert response.status_code == 201, (label, response.text)
        body = response.json()
        print(
            f"  {label} ({version}, {layout}): "
            + ", ".join(f"{SERVED_AS[k]} {body[SERVED_AS[k]]:.6f}" for k in SERVED_AS)
        )
        assert body["source"] == "gpx" and body["source_session_id"] is None
        assert body["name"] == f"{label} course"
        for key, field in SERVED_AS.items():
            tolerance = 1e-3 if key in METRES else 1e-6
            assert abs(body[field] - expected[key]) <= 1e-9 * max(1.0, abs(expected[key])), (
                label,
                field,
                expected[key],
            )
            if printed[key] is not None:
                assert abs(body[field] - printed[key]) <= tolerance, (label, field, body[field], printed[key])
    assert _course_count() == len(PROFILES)


# ---------------------------------------------------------------------------
# GPX refusals
# ---------------------------------------------------------------------------

_TWO = [(0.0, 0.0, 10.0), (0.001, 0.0, 11.0)]
_HEADER = '<?xml version="1.0" encoding="UTF-8"?>'
_GPX_OPEN = f'<gpx version="1.1" creator="t" xmlns="{NS["1.1"]}">'


def _trk(points) -> str:
    return "<trk><trkseg>" + "".join(_pt("trkpt", *p) for p in points) + "</trkseg></trk>"


REFUSED = [
    ("not_xml", b"this is not xml at all", "course_not_gpx", None),
    (
        "other_root",
        (_HEADER + '<kml xmlns="http://www.opengis.net/kml/2.2">' + _trk(_TWO) + "</kml>").encode(),
        "course_not_gpx",
        None,
    ),
    (
        "dtd",
        (_HEADER + '<!DOCTYPE gpx SYSTEM "gpx.dtd">' + _GPX_OPEN + _trk(_TWO) + "</gpx>").encode(),
        "course_not_gpx",
        None,
    ),
    (
        "entity",
        (
            _HEADER
            + '<!DOCTYPE gpx [<!ENTITY lol "ENTITYEXPANDEDTEXT"><!ENTITY lol2 "&lol;&lol;&lol;">]>'
            + _GPX_OPEN
            + "<metadata><name>&lol2;</name></metadata>"
            + _trk(_TWO)
            + "</gpx>"
        ).encode(),
        "course_not_gpx",
        None,
    ),
    ("one_point", (_HEADER + _GPX_OPEN + _trk(_TWO[:1]) + "</gpx>").encode(), "course_too_few_points", None),
    (
        "all_points_identical",
        (_HEADER + _GPX_OPEN + _trk([_TWO[0]] * 3) + "</gpx>").encode(),
        "course_too_few_points",
        None,
    ),
    (
        "no_ele",
        (_HEADER + _GPX_OPEN + _trk([_TWO[0], (0.001, 0.0, None), (0.002, 0.0, 1.0)]) + "</gpx>").encode(),
        "course_point_invalid",
        1,
    ),
    (
        "non_finite_ele",
        (_HEADER + _GPX_OPEN + _trk([*_TWO, (0.002, 0.0, "NaN")]) + "</gpx>").encode(),
        "course_point_invalid",
        2,
    ),
    (
        "lat_91",
        (_HEADER + _GPX_OPEN + _trk([(91.0, 0.0, 1.0), *_TWO]) + "</gpx>").encode(),
        "course_point_invalid",
        0,
    ),
    (
        "lon_181",
        (_HEADER + _GPX_OPEN + _trk([*_TWO, (0.002, 181.0, 1.0)]) + "</gpx>").encode(),
        "course_point_invalid",
        2,
    ),
    # A stray point 3 degrees north (about 333 km) makes L over 250 km.
    (
        "over_250_km",
        (_HEADER + _GPX_OPEN + _trk([*_TWO, (3.0, 0.0, 12.0)]) + "</gpx>").encode(),
        "course_too_long",
        None,
    ),
]


@pytest.mark.parametrize(("data", "code", "index"), [r[1:] for r in REFUSED], ids=[r[0] for r in REFUSED])
def test_each_refused_file_is_422_and_stores_nothing(
    client: TestClient, data: bytes, code: str, index: int | None
) -> None:
    """Each refused input of AC3 is a 422 with its code (and the point's index where one is named),
    nothing is stored, and no entity is expanded into the reply."""
    response = _post_gpx(client, data)
    print(f"  {response.status_code} {response.text}")
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert detail["code"] == code
    assert isinstance(detail["message"], str) and detail["message"]
    if index is None:
        assert "index" not in detail
    else:
        assert detail["index"] == index
    if code == "course_too_long":
        assert "over the 250000 m limit" in detail["message"]
    assert "ENTITYEXPANDEDTEXT" not in response.text
    assert _course_count() == 0
    assert client.get("/courses").json() == []


def test_unknown_xml_encoding_is_course_not_gpx(client: TestClient) -> None:
    """A GPX file whose XML declaration names an unknown encoding (expat raises ``LookupError``) is
    422 ``course_not_gpx`` "the file is not XML", not a 500; nothing is stored."""
    data = (
        '<?xml version="1.0" encoding="x-nonsense"?>' + _GPX_OPEN + _trk(_TWO) + "</gpx>"
    ).encode()
    response = _post_gpx(client, data)
    print(f"  {response.status_code} {response.text}")
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == {"code": "course_not_gpx", "message": "the file is not XML"}
    assert _course_count() == 0


# Finite elevations large enough that the profile's arithmetic overflows: the resample's
# interpolation, the 3-sample mean, a grade or the climb sum. Ten points 11 m apart along
# longitude 0.
_HUGE_ELEVATIONS = {
    "constant_6e307": [6e307] * 10,
    "constant_9e307": [9e307] * 10,
    "constant_1e308": [1e308] * 10,
    "alternating_1e308": [1e308 if k % 2 == 0 else -1e308 for k in range(10)],
}


@pytest.mark.parametrize("label", list(_HUGE_ELEVATIONS))
def test_huge_elevations_are_refused_not_500(client: TestClient, label: str) -> None:
    """Each elevation is finite, so the reader accepts it, but the profile computes a non-finite
    value from it. The course is refused as 422 ``course_not_gpx`` with a plain sentence and nothing
    is stored. (No plausibility bound is applied: a finite but implausible course whose figures stay
    finite is still accepted.)"""
    points = [(k * 11.0 / METRES_PER_DEGREE, 0.0, ele) for k, ele in enumerate(_HUGE_ELEVATIONS[label])]
    response = _post_gpx(client, (_HEADER + _GPX_OPEN + _trk(points) + "</gpx>").encode())
    print(f"  {label}: {response.status_code} {response.text}")
    assert response.status_code == 422, response.text
    assert response.json()["detail"] == {
        "code": "course_not_gpx",
        "message": "the elevations are too large to read",
    }
    assert _course_count() == 0


def test_large_but_finite_figures_are_still_accepted(client: TestClient) -> None:
    """The overflow screen is not a plausibility bound: 1e307 m everywhere profiles to finite
    figures and is stored (201)."""
    points = [(k * 11.0 / METRES_PER_DEGREE, 0.0, 1e307) for k in range(10)]
    response = _post_gpx(client, (_HEADER + _GPX_OPEN + _trk(points) + "</gpx>").encode())
    print(f"  {response.status_code} {response.text[:200]}")
    assert response.status_code == 201, response.text
    assert _course_count() == 1


def test_over_ceiling_declared_is_413(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """A file whose declared length is over the ceiling (plus the multipart allowance) is the
    middleware's plain-text 413, read at request time; nothing is stored."""
    monkeypatch.setattr(main_module, "MAX_UPLOAD_BYTES", 100)
    data = gpx_file(oracle.points(*oracle.hill(HALF)))
    assert len(data) > 100 + main_module._MULTIPART_FRAMING_ALLOWANCE_BYTES
    response = _post_gpx(client, data)
    print(f"  {response.status_code} {response.headers.get('content-type')} {response.text}")
    assert response.status_code == 413
    assert response.text == "upload exceeds 100 byte limit"
    assert _course_count() == 0


def test_over_ceiling_chunked_is_413(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """A chunked body (no declared length) past the ceiling is the route's own 413; the same file
    under a ceiling one byte larger is stored, so the guard counts the file's bytes exactly."""
    data = gpx_file(oracle.points([0.0, HALF], [0.0, 0.0]))
    boundary = "courseboundary"
    body = (
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="c.gpx"\r\n'
            "Content-Type: application/gpx+xml\r\n\r\n"
        ).encode()
        + data
        + f"\r\n--{boundary}--\r\n".encode()
    )

    def chunks():
        for start in range(0, len(body), 64):
            yield body[start : start + 64]

    headers = {"content-type": f"multipart/form-data; boundary={boundary}"}
    monkeypatch.setattr(main_module, "MAX_UPLOAD_BYTES", len(data) - 1)
    response = client.post("/courses", content=chunks(), headers=headers)
    print(f"  cap {len(data) - 1}: {response.status_code} {response.text}")
    assert response.status_code == 413, response.text
    assert response.json()["detail"] == f"upload exceeds {len(data) - 1} byte limit"
    assert _course_count() == 0
    monkeypatch.setattr(main_module, "MAX_UPLOAD_BYTES", len(data))
    stored = client.post("/courses", content=chunks(), headers=headers)
    print(f"  cap {len(data)}: {stored.status_code}")
    assert stored.status_code == 201, stored.text
    assert _course_count() == 1


def test_same_bytes_twice_one_course(client: TestClient) -> None:
    """The same bytes posted twice serve one course: 201, then 200 with the same id and the first
    name; a file differing by one byte is another course."""
    data = gpx_file(oracle.points(*oracle.hill(HALF)), name="From the file")
    first = _post_gpx(client, data, name="First name")
    second = _post_gpx(client, data, name="Second name")
    print(f"  {first.status_code} {first.json()['name']} / {second.status_code} {second.json()['name']}")
    assert first.status_code == 201 and second.status_code == 200
    assert second.json() == first.json()
    assert second.json()["name"] == "First name"
    assert _course_count() == 1
    other = _post_gpx(client, data + b" ")
    assert other.status_code == 201 and other.json()["id"] != first.json()["id"]
    assert other.json()["name"] == "From the file"
    unnamed = _post_gpx(client, gpx_file(oracle.points([0.0, HALF], [0.0, 0.0])), filename="loop.gpx")
    assert unnamed.json()["name"] == "loop.gpx"


def test_list_newest_first(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """``GET /courses`` serves every course newest first with its stored figures, and writes nothing."""
    ids = []
    for n, (s, e) in enumerate((oracle.hill(HALF), oracle.wall(), oracle.net_downhill())):
        monkeypatch.setattr(main_module, "_utcnow", lambda n=n: NOW + timedelta(minutes=n))
        response = _post_gpx(client, gpx_file(oracle.points(s, e)))
        assert response.status_code == 201, response.text
        ids.append(response.json())
    before = _store_files()
    listed = client.get("/courses")
    assert listed.status_code == 200
    print(f"  {[(c['created_at'], round(c['hill_ratio'], 6)) for c in listed.json()]}")
    assert listed.json() == list(reversed(ids))
    assert _store_files() == before


def test_unknown_course_is_404(client: TestClient) -> None:
    """An unknown id is 404 ``course_not_found``; a stored one is served as it was added."""
    response = client.get("/courses/no-such-course")
    print(f"  {response.status_code} {response.text}")
    assert response.status_code == 404
    assert response.json() == {"detail": "course_not_found"}
    added = _post_gpx(client, gpx_file(oracle.points(*oracle.hill(HALF)))).json()
    assert client.get(f"/courses/{added['id']}").json() == added


def _store_files() -> dict[str, bytes]:
    data_dir = db_module._load_config_cached().data_dir
    return {p.name: p.read_bytes() for p in sorted(data_dir.iterdir()) if p.is_file()}


# ---------------------------------------------------------------------------
# Run courses
# ---------------------------------------------------------------------------

SPEED = 3.5  # m/s, 1 Hz records
METRES_PER_DEGREE = oracle.METRES_PER_DEGREE


def _hill_altitude(d: float) -> float:
    """A 40 m hill between 1000 and 3000 m, a 20 m dip from 3500 to 4500 m, flat elsewhere."""
    if 1000.0 <= d <= 3000.0:
        return 100.0 + 40.0 * math.sin(math.pi * (d - 1000.0) / 2000.0)
    if 3500.0 <= d <= 4500.0:
        return 100.0 - 20.0 * math.sin(math.pi * (d - 3500.0) / 1000.0)
    return 100.0


def _records(n: int = 1600, *, positions: bool = True) -> list[Record]:
    out = []
    for k in range(n):
        d = SPEED * k
        out.append(
            Record(
                t=float(k),
                distance=d,
                speed=SPEED,
                altitude=_hill_altitude(d),
                heart_rate=150.0,
                lat=d / METRES_PER_DEGREE if positions else None,
                lon=0.0 if positions else None,
            )
        )
    return out


def _store_run(
    records: list[Record], *, day: int = 1, sport: str = "running", name: str | None = "Hill loop"
) -> str:
    start_time = datetime(2026, 11, day, 7, 0, tzinfo=UTC).isoformat()
    session = Session(
        session_id=derive_session_id("fr945", start_time),
        sport=sport,
        source_vendor="garmin",
        start_time=start_time,
        source_device="fr945",
        timer_time_s=records[-1].t,
        quality_flags=[],
        summary={"duration_s": records[-1].t, "distance_m": records[-1].distance},
        context=Context(),
        name=name,
    )
    conn = db_module.get_connection()
    try:
        db_module.init_schema(conn)
        db_module.persist(conn, session, records, [], {})
    finally:
        conn.close()
    return session.session_id


def _from_run(client: TestClient, session_id: str, name: str | None = None):
    return client.post("/courses/from-run", json={"session_id": session_id, "name": name})


def _features(client: TestClient, session_id: str) -> dict:
    response = client.get(f"/sessions/{session_id}/features")
    assert response.status_code == 200, response.text
    return response.json()


def test_from_run_serves_the_runs_figures(client: TestClient) -> None:
    """A fully graded run is a 201 ``Course`` with the run path's figures (features of the same
    session), source ``run``, ``source_session_id`` the run, interpolated 0, and a stored profile on
    the 5 m grid holding the run's positions."""
    session_id = _store_run(_records())
    features = _features(client, session_id)
    f = {k: v["value"] for k, v in features["features"].items()}
    assert features["gap_coverage"] == 1.0
    response = _from_run(client, session_id)
    print(f"  {response.status_code} {response.text}")
    assert response.status_code == 201, response.text
    body = response.json()
    assert set(body) == COURSE_FIELDS
    assert body["source"] == "run" and body["source_session_id"] == session_id
    assert body["name"] == "2026-11-01 Hill loop"
    assert body["length_m"] == f["distance_m"]
    assert body["hill_ratio"] == f["avg_pace_s_per_km"] / f["gap_avg_pace_s_per_km"]
    assert body["hill_ratio"] > 1.001  # the hill is priced, not a flat ratio
    assert body["climb_m"] == f["total_ascent_m"] and body["descent_m"] == f["total_descent_m"]
    assert body["climb_m"] > 50.0
    assert body["interpolated_fraction"] == 0.0
    assert body["clamped_fraction"] == features["grade_clamped_fraction"]
    assert body["created_at"] == NOW.isoformat()
    conn = db_module.get_connection()
    try:
        stored = db_module.read_course(conn, body["id"])
    finally:
        conn.close()
    grid = stored["profile"]
    assert grid["grid_m"] == 5
    assert grid["distance_m"][:3] == [0.0, 5.0, 10.0]
    assert grid["distance_m"][-1] == pytest.approx(f["distance_m"], abs=1e-9)
    assert len(grid["distance_m"]) == len(grid["elevation_m"]) == len(grid["lat"]) == len(grid["lon"])
    assert grid["lat"][1] == pytest.approx(5.0 / METRES_PER_DEGREE, abs=1e-12) and set(grid["lon"]) == {0.0}
    assert body["net_elevation_m"] == pytest.approx(grid["elevation_m"][-1] - grid["elevation_m"][0], abs=0)
    # A run without positions (a fixture with positions stripped) stores a profile without them.
    bare = _from_run(client, _store_run(_records(positions=False), day=2))
    assert bare.status_code == 201, bare.text
    conn = db_module.get_connection()
    try:
        bare_grid = db_module.read_course(conn, bare.json()["id"])["profile"]
    finally:
        conn.close()
    assert bare_grid["lat"] is None and bare_grid["lon"] is None
    assert bare.json()["hill_ratio"] == body["hill_ratio"]


def test_from_run_twice_is_200_with_the_first_name(client: TestClient) -> None:
    """A second add of the same run serves the stored course: 200, the same id, the first name."""
    session_id = _store_run(_records())
    first = _from_run(client, session_id, "Hill course")
    second = _from_run(client, session_id, "Another name")
    print(f"  {first.status_code} {first.json()['name']} / {second.status_code} {second.json()['name']}")
    assert first.status_code == 201 and second.status_code == 200
    assert second.json() == first.json()
    assert second.json()["name"] == "Hill course"
    assert _course_count() == 1


# 23:30 on 2026-06-06 in Vancouver (PDT, UTC-7) is 06:30 on 2026-06-07 in UTC: a name dated by the
# UTC day would read 2026-06-07.
LATE_RUN = datetime(2026, 6, 7, 6, 30, tzinfo=UTC)


def _late_half(isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """The store served under America/Vancouver, holding the flat 21 km run "Late half" at 23:30
    local time on 2026-06-06."""
    goal_seed._install_zone(isolated_data_dir, monkeypatch, "America/Vancouver")
    return goal_seed._store(LATE_RUN, 21000.0, 5600.0, name="Late half")


def test_run_course_default_name_is_local_date_and_run_name(
    client: TestClient, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run added with no name is named ``"<local date> <run name>"``, the date the run's day in
    ``athlete_timezone``, not its UTC day."""
    session_id = _late_half(isolated_data_dir, monkeypatch)
    response = _from_run(client, session_id)
    print(f"  {response.status_code} {response.json().get('name')!r}")
    assert response.status_code == 201, response.text
    assert response.json()["name"] == "2026-06-06 Late half"
    conn = db_module.get_connection()
    try:
        stored = db_module.read_course(conn, response.json()["id"])
    finally:
        conn.close()
    assert stored["name"] == "2026-06-06 Late half"


def test_run_course_explicit_name_is_kept(
    client: TestClient, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A name given with the run is stored as given, with no date put before it."""
    session_id = _late_half(isolated_data_dir, monkeypatch)
    response = _from_run(client, session_id, "Morning")
    print(f"  {response.status_code} {response.json().get('name')!r}")
    assert response.status_code == 201, response.text
    assert response.json()["name"] == "Morning"


def test_run_course_without_a_name_is_named_by_date(client: TestClient) -> None:
    """A run whose stored name is null is named by its local date alone (zone UTC here), never by
    its session id."""
    session_id = _store_run(_records(), name=None)
    response = _from_run(client, session_id)
    print(f"  {response.status_code} {response.json().get('name')!r}")
    assert response.status_code == 201, response.text
    assert response.json()["name"] == "2026-11-01"


def test_run_course_added_again_keeps_its_first_name(
    client: TestClient, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same run added again, with or without a name, is a 200 serving the stored course under
    the name it was first given."""
    session_id = _late_half(isolated_data_dir, monkeypatch)
    first = _from_run(client, session_id)
    again = _from_run(client, session_id)
    renamed = _from_run(client, session_id, "Another name")
    print(f"  {first.status_code} {first.json()['name']!r} / {again.status_code} / {renamed.status_code}")
    assert first.status_code == 201 and again.status_code == 200 and renamed.status_code == 200
    assert again.json() == first.json() == renamed.json()
    assert again.json()["name"] == "2026-06-06 Late half"
    assert _course_count() == 1


def test_from_run_default_name_stripped_and_capped(
    client: TestClient, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The default name strips the run's name, so a whitespace-only run name gives the local date
    alone, and is cut to the 200 characters a given name may hold (IDEA-263 item 5)."""
    goal_seed._install_zone(isolated_data_dir, monkeypatch, "America/Vancouver")
    blank_id = goal_seed._store(LATE_RUN, 21000.0, 5600.0, name="   ")
    long_id = goal_seed._store(LATE_RUN - timedelta(hours=1), 21000.0, 5600.0, name="x" * 195)
    blank = _from_run(client, blank_id)
    long = _from_run(client, long_id)
    print(f"  {blank.status_code} {blank.json().get('name')!r} / {long.status_code} {len(long.json()['name'])}")
    assert blank.status_code == 201, blank.text
    assert blank.json()["name"] == "2026-06-06"
    assert long.status_code == 201, long.text
    assert long.json()["name"] == ("2026-06-06 " + "x" * 195)[:200]
    assert len(long.json()["name"]) == 200


def test_from_run_empty_name_takes_the_default(
    client: TestClient, isolated_data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A given empty name takes the default, as absent or null does (athlete, planning 2026-12-16)."""
    session_id = _late_half(isolated_data_dir, monkeypatch)
    response = _from_run(client, session_id, "")
    print(f"  {response.status_code} {response.json().get('name')!r}")
    assert response.status_code == 201, response.text
    assert response.json()["name"] == "2026-06-06 Late half"


def test_from_run_partly_graded_is_422_naming_the_share(client: TestClient) -> None:
    """A run with a stretch without altitude (coverage below 1) is 422 ``course_run_not_graded``
    with the share served; a run that spans no distance (coverage unavailable) names a null share.
    Nothing is stored."""
    records = _records()
    for r in records[400:500]:  # 350 m without altitude
        r.altitude = None
    session_id = _store_run(records)
    share = _features(client, session_id)["gap_coverage"]
    assert 0.0 < share < 1.0
    response = _from_run(client, session_id)
    print(f"  {response.status_code} {response.text}")
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "course_run_not_graded"
    assert detail["gap_coverage"] == share
    assert f"{share:.6f}" in detail["message"]
    standing = [
        Record(t=float(k), distance=0.0, speed=0.0, altitude=100.0, heart_rate=90.0) for k in range(300)
    ]
    standing_id = _store_run(standing, day=2)
    assert _features(client, standing_id)["gap_coverage"] is None
    unavailable = _from_run(client, standing_id)
    print(f"  {unavailable.status_code} {unavailable.text}")
    assert unavailable.status_code == 422
    assert unavailable.json()["detail"]["code"] == "course_run_not_graded"
    assert unavailable.json()["detail"]["gap_coverage"] is None
    assert "unavailable" in unavailable.json()["detail"]["message"]
    assert _course_count() == 0


def test_from_run_graded_all_but_7_m_is_422(client: TestClient) -> None:
    """The bar is all of the run, not nearly all: an 84 km run with 13 records (45.5 m) without
    altitude leaves two 3.5 m segments with no altitude in their +-25 m window, so 7 m of 84 km is
    ungraded and the share is about 0.99992, above 0.9999. It is still 422
    ``course_run_not_graded`` naming that share, and nothing is stored."""
    records = _records(24000)
    for r in records[800:813]:
        r.altitude = None
    session_id = _store_run(records)
    share = _features(client, session_id)["gap_coverage"]
    print(f"  coverage {share!r}, ungraded {(1 - share) * records[-1].distance:.3f} m")
    assert 0.9999 < share < 1.0
    response = _from_run(client, session_id)
    print(f"  {response.status_code} {response.text}")
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "course_run_not_graded"
    assert detail["gap_coverage"] == share
    assert _course_count() == 0


def test_from_run_not_running_is_422(client: TestClient) -> None:
    """A session that is not a run is 422 ``course_session_not_running`` naming its sport."""
    session_id = _store_run(_records(), sport="cycling")
    response = _from_run(client, session_id)
    print(f"  {response.status_code} {response.text}")
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "course_session_not_running"
    assert response.json()["detail"]["sport"] == "cycling"
    assert _course_count() == 0


def test_from_run_unknown_is_404_session_not_found(client: TestClient) -> None:
    """An unknown session is 404 with the code ``session_not_found``, not the older sentence."""
    response = _from_run(client, "no-such-session")
    print(f"  {response.status_code} {response.text}")
    assert response.status_code == 404
    assert response.json() == {"detail": "session_not_found"}
    assert _course_count() == 0


def test_from_run_session_deleted_between_reads_is_404(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A session deleted after its features are read and before its name and start are read (the
    name reader answers None) is 404 ``session_not_found``, not a 500. Nothing is stored."""
    session_id = _store_run(_records())
    monkeypatch.setattr(db_module, "read_session_name_and_start", lambda conn, sid: None)
    response = _from_run(client, session_id)
    print(f"  {response.status_code} {response.text}")
    assert response.status_code == 404
    assert response.json() == {"detail": "session_not_found"}
    assert _course_count() == 0


def test_from_run_stationary_pause_same_ratio(client: TestClient) -> None:
    """A run with a stationary pause (the timer stopped for 120 s at 2.1 km, the runner standing
    still) gives the same ``hill_ratio`` to 1e-12 as the run without it, and the same length."""
    plain = _records()
    paused = _records()
    k = 600
    pause = Record(
        t=plain[k].t + 120.0,
        distance=plain[k].distance,
        speed=0.0,
        altitude=plain[k].altitude,
        heart_rate=120.0,
        lat=plain[k].lat,
        lon=plain[k].lon,
    )
    for r in paused[k + 1 :]:
        r.t += 120.0
    paused.insert(k + 1, pause)
    a = _from_run(client, _store_run(plain, day=1)).json()
    b = _from_run(client, _store_run(paused, day=2)).json()
    print(f"  without {a['hill_ratio']!r}, with the pause {b['hill_ratio']!r}")
    assert abs(a["hill_ratio"] - b["hill_ratio"]) <= 1e-12
    assert a["length_m"] == b["length_m"]


def test_from_run_60_m_moving_gap_not_graded(client: TestClient) -> None:
    """A seeded 60 m moving gap (no record within 25 m of its midpoint) leaves that stretch
    ungraded, so the run is 422 ``course_run_not_graded``; the same run whole is a course."""
    whole = _records()
    gapped = _records()
    n_dropped = round(60.0 / SPEED) - 1  # 16 records dropped: one segment of 17 s and 59.5 m
    del gapped[800 : 800 + n_dropped]
    span = gapped[800].distance - gapped[799].distance
    assert span > 50.0 and gapped[800].t - gapped[799].t > 5.0
    gapped_id = _store_run(gapped, day=2)
    features = _features(client, gapped_id)
    print(f"  gap {span} m, coverage {features['gap_coverage']}, flags {features['flags']}")
    assert "moving_gap" in features["flags"]
    response = _from_run(client, gapped_id)
    print(f"  {response.status_code} {response.text}")
    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "course_run_not_graded"
    assert _from_run(client, _store_run(whole, day=1)).status_code == 201


def test_a_run_course_over_250_km_is_refused(client: TestClient) -> None:
    """A fully graded run longer than 250 km is 422 ``course_too_long`` with the GPX path's detail
    shape (code and message, the length named), and nothing is stored. The run is sparse to stay
    cheap: a record every 5 s and 40 m (sampled segments, so no moving gap), 6260 records, 250.4 km."""
    records = [
        Record(t=5.0 * k, distance=40.0 * k, speed=8.0, altitude=100.0 + (k % 50) * 0.2, heart_rate=150.0)
        for k in range(6261)
    ]
    session_id = _store_run(records)
    features = _features(client, session_id)
    length = features["features"]["distance_m"]["value"]
    print(f"  distance {length} m, coverage {features['gap_coverage']}")
    assert length > 250000.0
    assert features["gap_coverage"] == 1.0  # only the length can refuse it
    response = _from_run(client, session_id)
    print(f"  {response.status_code} {response.text}")
    assert response.status_code == 422, response.text
    detail = response.json()["detail"]
    assert set(detail) == {"code", "message"}
    assert detail["code"] == "course_too_long"
    assert f"the course is {length:.1f} m long, over the 250000 m limit" == detail["message"]
    assert _course_count() == 0
    assert client.get("/courses").json() == []


def test_run_deleted_course_still_served(client: TestClient) -> None:
    """After ``DELETE /sessions/{id}`` of the run, the course is served unchanged, by id and in the
    list, and a goal pointing at it still does."""
    session_id = _store_run(_records())
    course = _from_run(client, session_id).json()
    conn = db_module.get_connection()
    try:
        goal = db_module.write_goal(
            conn,
            name="Hill half",
            race_date="2026-12-13",
            distance_m=HALF,
            target_time_s=None,
            now=NOW.isoformat(),
            course_id=course["id"],
        )
        profile_before = db_module.read_course(conn, course["id"])["profile"]
    finally:
        conn.close()
    deleted = client.delete(f"/sessions/{session_id}")
    assert deleted.status_code == 204
    assert client.get(f"/sessions/{session_id}").status_code == 404
    served = client.get(f"/courses/{course['id']}")
    print(f"  after delete: {served.status_code} {served.text}")
    assert served.status_code == 200 and served.json() == course
    assert client.get("/courses").json() == [course]
    conn = db_module.get_connection()
    try:
        active = db_module.read_active_goal(conn)
        assert db_module.read_course(conn, course["id"])["profile"] == profile_before
    finally:
        conn.close()
    assert active["id"] == goal["id"] and active["course_id"] == course["id"]
    # Adding the deleted run again is the 404 of an unknown session; the stored course stands.
    assert _from_run(client, session_id).json() == {"detail": "session_not_found"}
    assert _course_count() == 1


# ---------------------------------------------------------------------------
# The contract
# ---------------------------------------------------------------------------

OPERATIONS = (
    ("/courses", "post", "addCourse", {"200", "201"}),
    ("/courses", "get", "listCourses", {"200"}),
    ("/courses/from-run", "post", "addCourseFromRun", {"200", "201"}),
    ("/courses/{course_id}", "get", "getCourse", {"200"}),
)


def test_course_schema_matches_the_contract(client: TestClient) -> None:
    """The four operations are ``implemented`` and exact to the served document (operation id, tag,
    success codes, request bodies); ``Course`` and ``CourseFromRunInput`` have the served
    properties, required sets and types; a live GPX course and a live run course validate against
    the contract's ``Course``, and dropping any field goes red."""
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    served = app.openapi()
    for path, method, operation_id, success in OPERATIONS:
        op = contract["paths"][path][method]
        built = served["paths"][path][method]
        print(f"  {method.upper()} {path}: {op['x-readiness']}, {sorted(op['responses'])}")
        assert op["x-readiness"] == "implemented"
        assert op["operationId"] == built["operationId"] == operation_id
        assert op["tags"] == built["tags"] == ["Goal"]
        assert (
            {c for c in op["responses"] if c.startswith("2")}
            == {c for c in built["responses"] if c.startswith("2")}
            == success
        )
    upload = contract["paths"]["/courses"]["post"]["requestBody"]["content"]["multipart/form-data"]["schema"]
    assert upload["required"] == ["file"] and set(upload["properties"]) == {"file", "name"}
    from_run = contract["paths"]["/courses/from-run"]["post"]["requestBody"]
    assert from_run["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/CourseFromRunInput"
    }
    listed = contract["paths"]["/courses"]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    assert listed == {"type": "array", "items": {"$ref": "#/components/schemas/Course"}}
    paths = list(contract["paths"])
    assert paths[-3:] == ["/courses", "/courses/from-run", "/courses/{course_id}"]

    for name in ("Course", "CourseFromRunInput"):
        ours, theirs = contract["components"]["schemas"][name], served["components"]["schemas"][name]
        assert set(ours["properties"]) == set(theirs["properties"]), name
        assert set(ours.get("required", [])) == set(theirs.get("required", [])), name
    assert set(contract["components"]["schemas"]["Course"]["properties"]) == COURSE_FIELDS
    visited, compared = contract_walk.walk(contract, served, ["Course", "CourseFromRunInput"])
    print(f"  walked {sorted(visited)}: {len(compared)} fields")
    assert visited == {"Course", "CourseFromRunInput"}
    assert list(contract["components"]["schemas"])[-2:] == ["Course", "CourseFromRunInput"]

    schema = {"$ref": "#/components/schemas/Course"}
    gpx_course = _post_gpx(client, gpx_file(oracle.points(*oracle.hill(HALF)))).json()
    run_course = _from_run(client, _store_run(_records())).json()
    for body in (gpx_course, run_course):
        assert contract_validate.validate(contract, schema, body) == []
        for key in body:
            changed = copy.deepcopy(body)
            changed.pop(key)
            assert contract_validate.validate(contract, schema, changed), key
        wrong = {**body, "source": "fit"}
        assert contract_validate.validate(contract, schema, wrong)
