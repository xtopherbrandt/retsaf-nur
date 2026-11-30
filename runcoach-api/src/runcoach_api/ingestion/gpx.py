"""Read a GPX file into a course's points and default name (F042 reference
section 2.2).

``read_gpx`` returns a ``GpxCourse`` or raises ``GpxRefused`` (the ingestion
package's pure-function-raises pattern; the HTTP status is chosen at the
route). Only the reading rules live here: distance, ``L = 0``, the length cap
and the 5 m grid belong to ``metrics/course.py``.

Parsing goes through ``defusedxml`` with DTDs, entities and external
references all forbidden. ``forbid_dtd`` defaults to False in defusedxml, so it
is passed explicitly; the standard library's ElementTree is never used here
because it expands internal entities.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import defusedxml
import defusedxml.ElementTree as SafeET

GPX_NAMESPACES = (
    "http://www.topografix.com/GPX/1/1",
    "http://www.topografix.com/GPX/1/0",
)


@dataclass(frozen=True)
class GpxCourse:
    """The points of a GPX file, in document order, and its default name.

    ``points`` holds ``(lat, lon, ele)`` tuples, every value finite, ``lat``
    within [-90, 90] and ``lon`` within [-180, 180]; there are at least two.
    """

    points: list[tuple[float, float, float]]
    name: str


class GpxRefused(Exception):
    """A GPX file the reader refuses, with its refusal code.

    ``code`` is ``course_not_gpx``, ``course_point_invalid`` or
    ``course_too_few_points``; ``index`` is the 0-based position of the
    offending point in the read order for ``course_point_invalid``, else None.
    """

    def __init__(self, code: str, detail: str, index: int | None = None) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.index = index


def _finite(text: str | None) -> float | None:
    if text is None:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _first_name(elements: list, tag: str) -> str | None:
    for element in elements:
        child = element.find(tag)
        if child is not None and child.text is not None and child.text.strip():
            return child.text.strip()
    return None


def read_gpx(data: bytes, filename: str) -> GpxCourse:
    """Parse GPX bytes into a ``GpxCourse``; raise ``GpxRefused`` otherwise."""
    try:
        root = SafeET.fromstring(
            data, forbid_dtd=True, forbid_entities=True, forbid_external=True
        )
    except defusedxml.DTDForbidden:
        raise GpxRefused("course_not_gpx", "the file declares a DTD") from None
    except defusedxml.EntitiesForbidden:
        raise GpxRefused("course_not_gpx", "the file declares an entity") from None
    except defusedxml.DefusedXmlException:
        raise GpxRefused("course_not_gpx", "the file references external content") from None
    except (SafeET.ParseError, ValueError, LookupError):
        # LookupError: expat's reply to an XML declaration naming an encoding it does not know.
        raise GpxRefused("course_not_gpx", "the file is not XML") from None

    tag = root.tag if isinstance(root.tag, str) else ""
    if tag == "gpx":
        prefix = ""
    elif tag.startswith("{") and tag.endswith("}gpx") and tag[1:-4] in GPX_NAMESPACES:
        prefix = tag[: -len("gpx")]
    else:
        raise GpxRefused("course_not_gpx", "the root element is not a GPX 1.0 or 1.1 gpx element")

    tracks = root.findall(f"{prefix}trk")
    routes = root.findall(f"{prefix}rte")
    point_elements = [
        point
        for track in tracks
        for segment in track.findall(f"{prefix}trkseg")
        for point in segment.findall(f"{prefix}trkpt")
    ]
    if not point_elements:
        point_elements = [point for route in routes for point in route.findall(f"{prefix}rtept")]

    points: list[tuple[float, float, float]] = []
    for index, element in enumerate(point_elements):
        lat = _finite(element.get("lat"))
        lon = _finite(element.get("lon"))
        ele_element = element.find(f"{prefix}ele")
        ele = _finite(ele_element.text) if ele_element is not None else None
        if lat is None or not -90.0 <= lat <= 90.0:
            raise GpxRefused(
                "course_point_invalid",
                f"point {index} has no finite latitude within -90 to 90",
                index,
            )
        if lon is None or not -180.0 <= lon <= 180.0:
            raise GpxRefused(
                "course_point_invalid",
                f"point {index} has no finite longitude within -180 to 180",
                index,
            )
        if ele is None:
            raise GpxRefused(
                "course_point_invalid", f"point {index} has no finite elevation", index
            )
        points.append((lat, lon, ele))

    if len(points) < 2:
        raise GpxRefused(
            "course_too_few_points", f"the file holds {len(points)} point(s), at least 2 needed"
        )

    name = (
        _first_name(root.findall(f"{prefix}metadata"), f"{prefix}name")
        or _first_name(tracks, f"{prefix}name")
        or _first_name(routes, f"{prefix}name")
        or filename
    )
    return GpxCourse(points=points, name=name)
