"""Helpers that build small synthetic routes in code for the tests.

All coordinates sit near the same made-up point in the open ocean that the
examples use (0.2 N 0.3 E), so no test describes a real place.
"""

from __future__ import annotations

import math
import os
import tempfile
from typing import List, Optional, Sequence, Tuple

from route_planner.geo import LocalProjection
from route_planner.gpx import Route, TrackPoint

ORIGIN = (0.20, 0.30)
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXAMPLES = os.path.join(REPO, "examples")


def proj() -> LocalProjection:
    return LocalProjection(*ORIGIN)


def route_from_xy(
    xy: Sequence[Tuple[float, float]],
    ele: Optional[Sequence[Optional[float]]] = None,
    seg_tags: Optional[list] = None,
    name: str = "test route",
) -> Route:
    p = proj()
    pts = []
    for i, (x, y) in enumerate(xy):
        lat, lon = p.to_latlon(x, y)
        pts.append(TrackPoint(lat, lon, None if ele is None else ele[i]))
    tags = list(seg_tags) if seg_tags is not None else [None] * (len(pts) - 1)
    return Route(name, pts, tags, "memory")


def straight_xy(length_m: float, step_m: float, heading_deg: float = 0.0, start=(0.0, 0.0)) -> List[Tuple[float, float]]:
    n = int(round(length_m / step_m))
    ux, uy = math.sin(math.radians(heading_deg)), math.cos(math.radians(heading_deg))
    return [(start[0] + ux * step_m * i, start[1] + uy * step_m * i) for i in range(n + 1)]


def circle_xy(radius_m: float, n: int, center=(0.0, 0.0)) -> List[Tuple[float, float]]:
    pts = [
        (center[0] + radius_m * math.sin(2 * math.pi * i / n), center[1] - radius_m * math.cos(2 * math.pi * i / n))
        for i in range(n)
    ]
    return pts + [pts[0]]


def gpx_text(points, name: str = "Test", namespace: str = "http://www.topografix.com/GPX/1/1", extra: str = "") -> str:
    """``points`` is a list of (lat, lon, ele_text_or_None, waytags_text_or_None)."""
    ns = f' xmlns="{namespace}"' if namespace else ""
    rows = []
    for lat, lon, ele, tags in points:
        e = f"<ele>{ele}</ele>" if ele is not None else ""
        t = f"<extensions><waytags>{tags}</waytags></extensions>" if tags is not None else ""
        rows.append(f'<trkpt lat="{lat}" lon="{lon}">{e}{t}</trkpt>')
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<gpx version="1.1" creator="test"{ns}>{extra}<metadata><name>{name}</name></metadata>'
        f"<trk><trkseg>{''.join(rows)}</trkseg></trk></gpx>\n"
    )


class TempDir:
    """Context manager for a temporary folder with a write() helper."""

    def __enter__(self) -> "TempDir":
        self._tmp = tempfile.TemporaryDirectory()
        self.path = self._tmp.name
        return self

    def __exit__(self, *exc) -> None:
        self._tmp.cleanup()

    def write(self, name: str, text: str) -> str:
        path = os.path.join(self.path, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path
