"""A stand-in for a BRouter server, so the find tests never use the network.

It answers a request with the legs between the waypoints, each bent sideways
so that it is ``detour`` times its straight length, around the same made-up
ocean point the other tests use. Way tags depend on the direction from the
start: north of it gravel, east paved, south a hard trail (``mtb:scale=3``,
above the default limit) and west fine gravel. Elevation rolls with position.
"""

from __future__ import annotations

import math
import urllib.parse
from typing import Callable, List, Optional, Tuple

from route_planner.geo import LocalProjection
from route_planner.search import AnswerError
from route_planner.synthetic import SyntheticRoute, geojson_text

from route_fixtures import ORIGIN

TAGS = {
    "N": {"highway": "track", "tracktype": "grade2", "surface": "gravel"},
    "E": {"highway": "tertiary", "surface": "asphalt"},
    "S": {"highway": "path", "surface": "dirt", "mtb:scale": "3"},
    "W": {"highway": "track", "surface": "fine_gravel"},
}
STEP_M = 100.0


def quadrant(x: float, y: float) -> str:
    if abs(y) >= abs(x):
        return "N" if y >= 0 else "S"
    return "E" if x >= 0 else "W"


def request_points(url: str) -> Tuple[List[Tuple[float, float]], str]:
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    pts = []
    for pair in query["lonlats"][0].split("|"):
        lon, lat = pair.split(",")
        pts.append((float(lat), float(lon)))
    return pts, query["profile"][0]


def bent_leg(a: Tuple[float, float], b: Tuple[float, float], detour: float) -> List[Tuple[float, float]]:
    """Points from a to b (b excluded) along two straight halves whose total is detour times |ab|."""
    (ax, ay), (bx, by) = a, b
    length = math.hypot(bx - ax, by - ay)
    if length == 0:
        return []
    bulge = (length / 2.0) * math.sqrt(max(detour * detour - 1.0, 0.0))
    mx, my = (ax + bx) / 2.0, (ay + by) / 2.0
    # Bulge to the same side whichever way the leg is ridden, so an out-and-back retraces itself.
    (ux, uy), (vx, vy) = sorted([a, b])
    px, py = -(vy - uy) / length, (vx - ux) / length
    peak = (mx + px * bulge, my + py * bulge)
    out: List[Tuple[float, float]] = []
    for p, q in ((a, peak), (peak, b)):
        n = max(1, int(math.hypot(q[0] - p[0], q[1] - p[1]) // STEP_M))
        out += [(p[0] + (q[0] - p[0]) * k / n, p[1] + (q[1] - p[1]) * k / n) for k in range(n)]
    return out


class FakeRouter:
    """Callable like ``search.http_fetch``; records every URL it is asked for.

    ``answer`` can replace the answer for a request: it gets (url, request
    number from 1) and returns bytes, raises, or returns None for the normal
    answer.
    """

    def __init__(self, detour: float = 1.25, answer: Optional[Callable[[str, int], Optional[bytes]]] = None) -> None:
        self.detour = detour
        self.answer = answer
        self.urls: List[str] = []

    def __call__(self, url: str) -> bytes:
        self.urls.append(url)
        if self.answer is not None:
            special = self.answer(url, len(self.urls))
            if special is not None:
                return special
        pts, profile = request_points(url)
        return self.route_bytes(pts, profile)

    def route_bytes(self, pts: List[Tuple[float, float]], profile: str = "gravel") -> bytes:
        proj = LocalProjection(*ORIGIN)
        xy = [proj.to_xy(lat, lon) for lat, lon in pts]
        start = xy[0]
        line: List[Tuple[float, float]] = []
        for a, b in zip(xy, xy[1:]):
            line += bent_leg(a, b, self.detour)
        line.append(xy[-1])
        if len(line) < 2:
            raise AnswerError("the server answered HTTP 400: start and end are the same point")
        latlons = [proj.to_latlon(x, y) for x, y in line]
        ele = [300.0 + 40.0 * math.sin(x / 1500.0) + 25.0 * math.cos(y / 1100.0) for x, y in line]
        tags = []
        for (x1, y1), (x2, y2) in zip(line, line[1:]):
            tags.append(dict(TAGS[quadrant((x1 + x2) / 2 - start[0], (y1 + y2) / 2 - start[1])]))
        route = SyntheticRoute(f"brouter_{profile}_0", latlons, ele, ele, tags)
        return geojson_text(route).encode("utf-8")
