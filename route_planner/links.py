"""Build BRouter links from waypoints.

Two links are produced:

* a brouter-web link (``#map=zoom/lat/lon/layer&lonlats=lon,lat;lon,lat&profile=...``)
  that opens the route for viewing and editing in a browser;
* a BRouter server request (``/brouter?lonlats=lon,lat|lon,lat&profile=...&format=geojson``)
  whose GeoJSON answer carries the way tags that ``screen`` and ``compare`` read.

This module only builds text. Nothing here makes a network request.
"""

from __future__ import annotations

import math
import re
from typing import List, Optional, Sequence, Tuple

from .geo import RouteError, cumulative_m, haversine_m
from .gpx import Route

DEFAULT_WEB = "https://brouter.de/brouter-web/"
DEFAULT_SERVER = "https://brouter.de/brouter"
DEFAULT_PROFILE = "trekking"
DEFAULT_LAYER = "standard"
MAX_WAYPOINTS = 100

_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def _check_name(value: str, what: str) -> str:
    if not _NAME.fullmatch(value or ""):
        raise RouteError(f"{what} {value!r} may only use letters, digits, '.', '_' and '-'")
    return value


def _check_base(url: str) -> str:
    if not re.fullmatch(r"https?://[^\s#?]+", url or ""):
        raise RouteError(f"base URL {url!r} must start with http:// or https:// and have no spaces, '?' or '#'")
    return url


def _check_points(points: Sequence[Tuple[float, float]]) -> None:
    if len(points) < 2:
        raise RouteError("a link needs at least two waypoints")
    if len(points) > MAX_WAYPOINTS:
        raise RouteError(f"{len(points)} waypoints is more than the {MAX_WAYPOINTS} this tool will put in a link")
    for lat, lon in points:
        if not (math.isfinite(lat) and math.isfinite(lon)) or abs(lat) > 90 or abs(lon) > 180:
            raise RouteError(f"invalid waypoint {lat!r},{lon!r}")


def _fmt(x: float) -> str:
    s = f"{x:.6f}"
    return "0.000000" if s == "-0.000000" else s


def _lonlats(points: Sequence[Tuple[float, float]], sep: str) -> str:
    return sep.join(f"{_fmt(lon)},{_fmt(lat)}" for lat, lon in points)


def zoom_for(points: Sequence[Tuple[float, float]]) -> int:
    """A web-map zoom level that fits the waypoints in a window ~1000 px wide."""
    lats = [p[0] for p in points]
    lons = [p[1] for p in points]
    span = max(max(lats) - min(lats), (max(lons) - min(lons)) * math.cos(math.radians(sum(lats) / len(lats))))
    if span <= 0:
        return 15
    z = math.floor(math.log2(360.0 * 1000.0 / 256.0 / (span * 1.3)))
    return int(min(17, max(3, z)))


def brouter_web_url(
    points: Sequence[Tuple[float, float]],
    profile: str = DEFAULT_PROFILE,
    base: str = DEFAULT_WEB,
    layer: str = DEFAULT_LAYER,
) -> str:
    """brouter-web link for (lat, lon) waypoints."""
    _check_points(points)
    _check_name(profile, "profile")
    _check_name(layer, "layer")
    _check_base(base)
    lats = [p[0] for p in points]
    lons = [p[1] for p in points]
    clat = (min(lats) + max(lats)) / 2
    clon = (min(lons) + max(lons)) / 2
    return (
        f"{base}#map={zoom_for(points)}/{clat:.5f}/{clon:.5f}/{layer}"
        f"&lonlats={_lonlats(points, ';')}&profile={profile}"
    )


def brouter_api_url(
    points: Sequence[Tuple[float, float]],
    profile: str = DEFAULT_PROFILE,
    base: str = DEFAULT_SERVER,
    fmt: str = "geojson",
) -> str:
    """BRouter server request for (lat, lon) waypoints."""
    _check_points(points)
    _check_name(profile, "profile")
    _check_base(base)
    if fmt not in ("geojson", "gpx", "kml"):
        raise RouteError("format must be geojson, gpx or kml")
    return f"{base}?lonlats={_lonlats(points, '|')}&profile={profile}&alternativeidx=0&format={fmt}"


def sample_waypoints(
    route: Route,
    every_m: Optional[float] = None,
    count: Optional[int] = None,
    include_farthest: bool = True,
) -> List[Tuple[float, float]]:
    """Start, evenly spaced points along the route, and end.

    Give either ``every_m`` (spacing) or ``count`` (total number of points,
    at least 2). Each waypoint is the track point nearest to its target
    distance. With ``include_farthest`` the point farthest from the start is
    added too (unless a waypoint is already within 200 m of it), so a router
    does not cut off the turnaround of an out-and-back.
    """
    latlons = route.latlons()
    cum = cumulative_m(latlons)
    total = cum[-1]
    if count is not None:
        if count < 2:
            raise RouteError("the waypoint count must be at least 2")
        targets = [total * k / (count - 1) for k in range(count)]
    else:
        if every_m is None or every_m <= 0:
            raise RouteError("the waypoint spacing must be positive")
        n = int(total // every_m)
        targets = [k * every_m for k in range(n + 1)]
        if total - targets[-1] > every_m * 0.25 or len(targets) < 2:
            targets.append(total)
        else:
            targets[-1] = total
    picked: List[int] = []
    j = 0
    for t in targets:
        while j < len(cum) - 1 and cum[j + 1] <= t:
            j += 1
        k = j
        if j + 1 < len(cum) and (cum[j + 1] - t) < (t - cum[j]):
            k = j + 1
        picked.append(k)
    if include_farthest:
        lat0, lon0 = latlons[0]
        far = max(range(len(latlons)), key=lambda i: (haversine_m(lat0, lon0, *latlons[i]), -i))
        if all(haversine_m(*latlons[far], *latlons[i]) > 200.0 for i in picked):
            picked.append(far)
            picked.sort()
    out: List[Tuple[float, float]] = []
    for k in picked:
        p = latlons[k]
        if not out or out[-1] != p:
            out.append(p)
    if len(out) < 2:
        out.append(latlons[-1])
    return out


def parse_point(text: str) -> Tuple[float, float]:
    """``"lat,lon"`` -> (lat, lon)."""
    parts = text.split(",")
    if len(parts) != 2:
        raise RouteError(f"waypoint {text!r} should look like LAT,LON")
    try:
        lat, lon = float(parts[0]), float(parts[1])
    except ValueError:
        raise RouteError(f"waypoint {text!r} should look like LAT,LON") from None
    _check_points([(lat, lon), (lat, lon)])
    return lat, lon
