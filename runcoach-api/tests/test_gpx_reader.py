"""The GPX reader (F042 reference section 2.2): points, default names and the
parser-level refusals.

GPX bytes are bytes literals (no newline translation). Points lie along
longitude 0 at ``lat = s / 111195.0797`` (9 decimals), as reference section 6
lays the course profiles out.
"""

from __future__ import annotations

import math

import pytest

from runcoach_api.ingestion.gpx import GpxCourse, GpxRefused, read_gpx

NS11 = b"http://www.topografix.com/GPX/1/1"
NS10 = b"http://www.topografix.com/GPX/1/0"


def _lat(s: float) -> str:
    return f"{s / 111195.0797:.9f}"


def _pt(tag: bytes, s: float, ele: float) -> bytes:
    return b'<%s lat="%s" lon="0"><ele>%s</ele></%s>' % (
        tag,
        _lat(s).encode(),
        repr(ele).encode(),
        tag,
    )


def _gpx(body: bytes, ns: bytes | None = NS11) -> bytes:
    xmlns = b' xmlns="%s"' % ns if ns is not None else b""
    return (
        b'<?xml version="1.0" encoding="UTF-8"?>\n<gpx version="1.1" creator="test"%s>'
        % xmlns
        + body
        + b"</gpx>\n"
    )


def _refused(data: bytes) -> GpxRefused:
    with pytest.raises(GpxRefused) as info:
        read_gpx(data, "course.gpx")
    return info.value


def test_tracks_and_segments_join_in_document_order() -> None:
    body = (
        b"<trk><trkseg>"
        + _pt(b"trkpt", 0, 10.0)
        + _pt(b"trkpt", 100, 11.0)
        + b"</trkseg><trkseg>"
        + _pt(b"trkpt", 200, 12.0)
        + b"</trkseg></trk><trk><trkseg>"
        + _pt(b"trkpt", 300, 13.0)
        + _pt(b"trkpt", 400, 14.0)
        + b"</trkseg></trk>"
        # Route points are ignored when any track point exists.
        + b"<rte>"
        + _pt(b"rtept", 900, 99.0)
        + b"</rte>"
    )
    course = read_gpx(_gpx(body), "c.gpx")
    assert isinstance(course, GpxCourse)
    assert [p[2] for p in course.points] == [10.0, 11.0, 12.0, 13.0, 14.0]
    assert [p[0] for p in course.points] == [float(_lat(s)) for s in (0, 100, 200, 300, 400)]
    assert all(p[1] == 0.0 for p in course.points)


def test_route_points_when_no_track_point() -> None:
    body = (
        b"<trk><name>empty</name><trkseg></trkseg></trk>"
        + b"<rte>"
        + _pt(b"rtept", 0, 5.0)
        + _pt(b"rtept", 50, 6.0)
        + b"</rte><rte>"
        + _pt(b"rtept", 100, 7.0)
        + b"</rte>"
    )
    course = read_gpx(_gpx(body), "c.gpx")
    assert [p[2] for p in course.points] == [5.0, 6.0, 7.0]
    assert [p[0] for p in course.points] == [float(_lat(s)) for s in (0, 50, 100)]


@pytest.mark.parametrize("ns", [NS11, NS10, None], ids=["gpx11", "gpx10", "no_namespace"])
def test_gpx_10_11_and_no_namespace_parse(ns: bytes | None) -> None:
    body = (
        b"<metadata><name>Meridian</name></metadata><trk><trkseg>"
        + _pt(b"trkpt", 0, 1.0)
        + _pt(b"trkpt", 10, 2.0)
        + b"</trkseg></trk>"
    )
    course = read_gpx(_gpx(body, ns), "c.gpx")
    assert [p[2] for p in course.points] == [1.0, 2.0]
    assert course.name == "Meridian"


def test_gpx_with_a_foreign_namespace_root_is_refused() -> None:
    body = b"<trk><trkseg>" + _pt(b"trkpt", 0, 1.0) + _pt(b"trkpt", 10, 2.0) + b"</trkseg></trk>"
    assert _refused(_gpx(body, b"http://example.com/not-gpx")).code == "course_not_gpx"


def test_default_name_order() -> None:
    pts = _pt(b"trkpt", 0, 1.0) + _pt(b"trkpt", 10, 2.0)
    rpts = _pt(b"rtept", 0, 1.0) + _pt(b"rtept", 10, 2.0)
    # metadata/name wins over trk/name.
    both = b"<metadata><name>Meta</name></metadata><trk><name>Track</name><trkseg>" + pts + b"</trkseg></trk>"
    assert read_gpx(_gpx(both), "f.gpx").name == "Meta"
    # Then the first trk/name.
    trk_only = (
        b"<metadata></metadata><trk><trkseg>"
        + pts
        + b"</trkseg></trk><trk><name>Second</name><trkseg>"
        + pts
        + b"</trkseg></trk><trk><name>Third</name></trk>"
    )
    assert read_gpx(_gpx(trk_only), "f.gpx").name == "Second"
    # Or the first rte/name when there is no track name.
    rte_only = b"<rte><name>Route</name>" + rpts + b"</rte>"
    assert read_gpx(_gpx(rte_only), "f.gpx").name == "Route"
    # Else the uploaded file name.
    bare = b"<trk><trkseg>" + pts + b"</trkseg></trk>"
    assert read_gpx(_gpx(bare), "whistler half.gpx").name == "whistler half.gpx"
    # A blank name element does not count as a name.
    blank = b"<metadata><name>  </name></metadata><trk><name>Track</name><trkseg>" + pts + b"</trkseg></trk>"
    assert read_gpx(_gpx(blank), "f.gpx").name == "Track"


def test_not_xml_is_course_not_gpx() -> None:
    for data in (b"", b"not xml at all", b"\x0e\x10\x9d\x08FIT", _gpx(b"<trk>")[:-12]):
        assert _refused(data).code == "course_not_gpx"


def test_unknown_xml_encoding_is_refused_at_the_reader() -> None:
    """An XML declaration naming an encoding expat does not know raises ``LookupError`` inside the
    parse; the reader refuses it as ``course_not_gpx`` "the file is not XML"."""
    data = _gpx(b"<trk><trkseg>" + _pt(b"trkpt", 0.0, 1.0) + _pt(b"trkpt", 10.0, 2.0) + b"</trkseg></trk>")
    data = data.replace(b'encoding="UTF-8"', b'encoding="x-nonsense"')
    refused = _refused(data)
    assert refused.code == "course_not_gpx"
    assert refused.detail == "the file is not XML"


def test_other_root_is_course_not_gpx() -> None:
    data = (
        b'<?xml version="1.0"?><TrainingCenterDatabase '
        b'xmlns="http://www.garmin.com/xmlschemas/TrainingCenterDatabase/v2"></TrainingCenterDatabase>'
    )
    assert _refused(data).code == "course_not_gpx"
    assert _refused(b"<kml><trk/></kml>").code == "course_not_gpx"


def test_dtd_is_refused() -> None:
    body = b"<trk><trkseg>" + _pt(b"trkpt", 0, 1.0) + _pt(b"trkpt", 10, 2.0) + b"</trkseg></trk>"
    data = b'<?xml version="1.0"?>\n<!DOCTYPE gpx SYSTEM "gpx.dtd">\n<gpx version="1.1">' + body + b"</gpx>"
    assert _refused(data).code == "course_not_gpx"


def test_entity_is_refused_and_not_expanded() -> None:
    data = (
        b'<?xml version="1.0"?>\n'
        b'<!DOCTYPE gpx [<!ENTITY a "EXPANDEDEXPANDED"><!ENTITY b "&a;&a;&a;&a;">]>\n'
        b'<gpx version="1.1"><metadata><name>&b;</name></metadata><trk><trkseg>'
        + _pt(b"trkpt", 0, 1.0)
        + _pt(b"trkpt", 10, 2.0)
        + b"</trkseg></trk></gpx>"
    )
    err = _refused(data)
    assert err.code == "course_not_gpx"
    assert "EXPANDED" not in str(err.detail)
    assert "EXPANDED" not in str(err)


def test_point_without_ele_names_its_index() -> None:
    body = (
        b"<trk><trkseg>"
        + _pt(b"trkpt", 0, 1.0)
        + _pt(b"trkpt", 10, 2.0)
        + b'<trkpt lat="%s" lon="0"></trkpt>' % _lat(20).encode()
        + _pt(b"trkpt", 30, 4.0)
        + b"</trkseg></trk>"
    )
    err = _refused(_gpx(body))
    assert err.code == "course_point_invalid"
    assert err.index == 2
    assert "2" in err.detail


@pytest.mark.parametrize("ele", [b"nan", b"inf", b"-inf", b"NaN", b"high", b""])
def test_non_finite_ele(ele: bytes) -> None:
    body = (
        b"<trk><trkseg>"
        + _pt(b"trkpt", 0, 1.0)
        + b'<trkpt lat="%s" lon="0"><ele>%s</ele></trkpt>' % (_lat(10).encode(), ele)
        + _pt(b"trkpt", 20, 3.0)
        + b"</trkseg></trk>"
    )
    err = _refused(_gpx(body))
    assert err.code == "course_point_invalid"
    assert err.index == 1


@pytest.mark.parametrize(
    ("lat", "lon", "ok"),
    [
        (b"91", b"0", False),
        (b"0", b"181", False),
        (b"-90.0000001", b"0", False),
        (b"0", b"-180.0000001", False),
        (b"nan", b"0", False),
        (b"0", b"inf", False),
        (b"", b"0", False),
        (None, b"0", False),
        (b"0", None, False),
        (b"90", b"180", True),
        (b"-90", b"-180", True),
    ],
)
def test_latitude_91_and_longitude_181(lat: bytes | None, lon: bytes | None, ok: bool) -> None:
    attrs = b""
    if lat is not None:
        attrs += b' lat="%s"' % lat
    if lon is not None:
        attrs += b' lon="%s"' % lon
    body = (
        b"<trk><trkseg>"
        + _pt(b"trkpt", 0, 1.0)
        + b"<trkpt%s><ele>2</ele></trkpt>" % attrs
        + b"</trkseg></trk>"
    )
    if ok:
        course = read_gpx(_gpx(body), "c.gpx")
        assert course.points[1] == (float(lat), float(lon), 2.0)
        assert all(math.isfinite(v) for p in course.points for v in p)
    else:
        err = _refused(_gpx(body))
        assert err.code == "course_point_invalid"
        assert err.index == 1


def test_fewer_than_two_points() -> None:
    one = b"<trk><trkseg>" + _pt(b"trkpt", 0, 1.0) + b"</trkseg></trk>"
    assert _refused(_gpx(one)).code == "course_too_few_points"
    assert _refused(_gpx(b"")).code == "course_too_few_points"


def test_reader_does_not_use_stdlib_elementtree() -> None:
    import inspect

    import runcoach_api.ingestion.gpx as gpx

    source = inspect.getsource(gpx)
    assert "import xml" not in source
    assert "from xml" not in source
