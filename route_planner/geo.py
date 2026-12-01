"""Distance and projection helpers on a spherical Earth.

Ride-sized areas (tens of kilometers) are small enough that a local
equirectangular projection keeps distances within a fraction of a percent of
the great-circle value, which is far below the noise in GPS or map data.
"""

from __future__ import annotations

import math
from typing import Sequence, Tuple

EARTH_RADIUS_M = 6371008.8  # mean Earth radius (IUGG)
M_PER_MILE = 1609.344
M_PER_FOOT = 0.3048


class RouteError(Exception):
    """A problem with the user's input that should be reported, not traced."""


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance in meters between two points given in degrees."""
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(_wrap_lon(lon2 - lon1))
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def _wrap_lon(dlon: float) -> float:
    """Wrap a longitude difference into [-180, 180)."""
    return (dlon + 180.0) % 360.0 - 180.0


class LocalProjection:
    """Equirectangular projection to meters around a reference point."""

    def __init__(self, lat0: float, lon0: float) -> None:
        self.lat0 = lat0
        self.lon0 = lon0
        self._kx = math.radians(1.0) * EARTH_RADIUS_M * math.cos(math.radians(lat0))
        self._ky = math.radians(1.0) * EARTH_RADIUS_M

    @classmethod
    def around(cls, latlons: Sequence[Tuple[float, float]]) -> "LocalProjection":
        """Projection centered on the bounding box of the given points."""
        lats = [p[0] for p in latlons]
        lons = [p[1] for p in latlons]
        lat0 = (min(lats) + max(lats)) / 2
        # Center longitudes relative to the first point so a route that
        # crosses the antimeridian does not average to the wrong side.
        ref = lons[0]
        rel = [_wrap_lon(lon - ref) for lon in lons]
        lon0 = ref + (min(rel) + max(rel)) / 2
        return cls(lat0, lon0)

    def to_xy(self, lat: float, lon: float) -> Tuple[float, float]:
        return (_wrap_lon(lon - self.lon0) * self._kx, (lat - self.lat0) * self._ky)

    def to_latlon(self, x: float, y: float) -> Tuple[float, float]:
        return (self.lat0 + y / self._ky, _wrap_lon(self.lon0 + x / self._kx))


def cumulative_m(latlons: Sequence[Tuple[float, float]]) -> list:
    """Cumulative great-circle distance in meters at each point (first is 0)."""
    out = [0.0]
    for (la1, lo1), (la2, lo2) in zip(latlons, latlons[1:]):
        out.append(out[-1] + haversine_m(la1, lo1, la2, lo2))
    return out


def point_segment_m(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    """Distance from point P to segment AB in projected meters."""
    dx = bx - ax
    dy = by - ay
    seg2 = dx * dx + dy * dy
    if seg2 == 0.0:
        return math.hypot(px - ax, py - ay)
    t = ((px - ax) * dx + (py - ay) * dy) / seg2
    t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))
