"""Read routes from GPX files and BRouter-style GeoJSON.

Two sources of OpenStreetMap way tags are understood:

* GPX has no standard field for way tags. A track point may carry
  ``<extensions><waytags>highway=track surface=gravel</waytags></extensions>``;
  the tags apply from that point onwards until the next point that carries a
  ``waytags`` element (an empty element means "untagged from here").
* BRouter's GeoJSON export has a ``messages`` table in the feature properties:
  a header row (Longitude, Latitude, Elevation, Distance, ..., WayTags, ...)
  and one row per stretch with constant tags. Longitude and Latitude are
  millionths of a degree and mark the end of the stretch; Distance is the
  stretch length in meters; WayTags is a space-separated ``key=value`` list.
"""

from __future__ import annotations

import bisect
import math
import os
import xml.etree.ElementTree as ET
import xml.parsers.expat
from dataclasses import dataclass, field
from typing import Dict, List, Optional
from xml.sax.saxutils import escape, quoteattr

from .fileio import load_json, read_input_bytes
from .geo import RouteError, cumulative_m, haversine_m

MAX_FILE_BYTES = 50 * 1024 * 1024
# A single jump longer than this between consecutive points is almost always
# a GPS glitch (recorded tracks sometimes hold a fix at 0,0) or a broken file.
MAX_JUMP_M = 50_000.0
# The tool is for single rides; longer inputs are refused rather than run slowly.
# This is great-circle length. Near a pole the flat projection the comparison
# and shape checks sample can be far longer, so compare.sample_line refuses a
# projected length over twice this.
MAX_ROUTE_M = 1_000_000.0
# Elevations outside this range (meters) are treated as missing.
MIN_ELE_M = -500.0
MAX_ELE_M = 9000.0

Tags = Dict[str, str]


@dataclass
class TrackPoint:
    lat: float
    lon: float
    ele: Optional[float] = None


@dataclass
class Route:
    """A route as an ordered list of points.

    ``seg_tags[i]`` holds the way tags of the stretch from ``points[i]`` to
    ``points[i + 1]`` (``None`` when unknown), so it is one shorter than
    ``points``. ``ignored_ele`` counts elevations in the file that were
    unreadable or outside ``MIN_ELE_M`` to ``MAX_ELE_M`` and so treated as
    missing.
    """

    name: str
    points: List[TrackPoint]
    seg_tags: List[Optional[Tags]] = field(default_factory=list)
    source: str = ""
    ignored_ele: int = 0

    def latlons(self) -> list:
        return [(p.lat, p.lon) for p in self.points]

    def cumulative_m(self) -> list:
        return cumulative_m(self.latlons())

    def length_m(self) -> float:
        return self.cumulative_m()[-1]

    def has_tags(self) -> bool:
        return any(t for t in self.seg_tags)


def parse_waytags(text: str) -> Tags:
    """Parse ``"highway=track surface=gravel"`` into a dict.

    Tokens without ``=`` are joined to the previous value, so values that
    contain spaces survive.
    """
    parts: Dict[str, List[str]] = {}
    last = None
    for token in text.split():
        if "=" in token and not token.startswith("="):
            key, value = token.split("=", 1)
            parts[key] = [value]
            last = key
        elif last is not None:
            parts[last].append(token)  # joined once at the end: appending to a string here is quadratic
    return {key: " ".join(words) for key, words in parts.items()}


def format_waytags(tags: Optional[Tags]) -> str:
    if not tags:
        return ""
    return " ".join(f"{k}={v}" for k, v in tags.items())


def load_route(path: str) -> Route:
    """Load a GPX or GeoJSON route, raising RouteError on user mistakes."""
    return route_from_bytes(read_input_bytes(path, MAX_FILE_BYTES), path)


def route_from_bytes(data: bytes, path: str) -> Route:
    """Parse GPX or GeoJSON already in memory; ``path`` labels errors and the route's source."""
    if len(data) > MAX_FILE_BYTES:
        raise RouteError(f"{path}: larger than {MAX_FILE_BYTES // (1024 * 1024)} MB")
    head = data[3:].lstrip()[:1] if data.startswith(b"\xef\xbb\xbf") else data.lstrip()[:1]
    if head in (b"{", b"["):
        route = _parse_geojson(data, path)
    else:
        route = _parse_gpx(data, path)
    if len(route.points) < 2:
        raise RouteError(f"{path}: the route has fewer than two points")
    first = route.points[0]
    if all(p.lat == first.lat and p.lon == first.lon for p in route.points):
        raise RouteError(f"{path}: every point is at the same place, so the route has no length")
    for p in route.points:
        if p.ele is not None and not (math.isfinite(p.ele) and MIN_ELE_M <= p.ele <= MAX_ELE_M):
            p.ele = None
            route.ignored_ele += 1
    check_extent(route, path)
    return route


def check_extent(route: Route, label: str) -> None:
    """Refuse a route with a jump longer than MAX_JUMP_M or a length over MAX_ROUTE_M.

    Both are cheap to check and stop a stray point from turning a day ride
    into a continent-sized input that every later step would have to cover.
    """
    total = 0.0
    for i, (a, b) in enumerate(zip(route.points, route.points[1:]), start=2):
        d = haversine_m(a.lat, a.lon, b.lat, b.lon)
        if d > MAX_JUMP_M:
            raise RouteError(
                f"{label}: point {i:,} is {d / 1000:,.0f} km from the point before it, which looks like a "
                f"GPS glitch or a gap in the file; remove the stray point or split the file "
                f"(the limit is {MAX_JUMP_M / 1000:,.0f} km between points)"
            )
        total += d
    if total > MAX_ROUTE_M:
        raise RouteError(
            f"{label}: the route is {total / 1000:,.0f} km long; this tool handles single rides of up to "
            f"{MAX_ROUTE_M / 1000:,.0f} km"
        )


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _children(elem: ET.Element, name: str) -> list:
    return [c for c in elem if _local(c.tag) == name]


def _child_text(elem: ET.Element, name: str) -> Optional[str]:
    for c in elem:
        if _local(c.tag) == name:
            return (c.text or "").strip()
    return None


def _coord(value: Optional[str], kind: str, path: str) -> float:
    try:
        x = float(value) if value is not None else math.nan
    except ValueError:
        x = math.nan
    limit = 90.0 if kind == "lat" else 180.0
    if not math.isfinite(x) or abs(x) > limit:
        raise RouteError(f"{path}: invalid {kind} value {value!r}")
    return x


def _ele(value: Optional[str]) -> Optional[float]:
    """Elevation as a float, None if absent, NaN if present but unreadable.

    load_route turns NaN, infinite and out-of-range values into None and
    counts them, so the output can say how many were ignored.
    """
    if value is None or value == "":
        return None
    try:
        return float(value)
    except ValueError:
        return math.nan


def _refuse_dtd(*_args) -> None:
    raise RouteError("GPX files with a DTD or entities are not supported")


def _check_no_dtd(data: bytes, path: str) -> None:
    """Refuse any document type declaration before ElementTree sees the file.

    The check runs inside expat, so it holds whatever the encoding (a UTF-16
    file hides ``<!DOCTYPE`` from a byte search). Refusing the DTD refuses
    every entity declaration with it, which rules out entity-expansion bombs
    even on expat versions without their own amplification limit.
    """
    parser = xml.parsers.expat.ParserCreate()
    parser.StartDoctypeDeclHandler = _refuse_dtd
    parser.EntityDeclHandler = _refuse_dtd
    try:
        parser.Parse(data, True)
    except RouteError as exc:
        raise RouteError(f"{path}: {exc}") from None
    except xml.parsers.expat.ExpatError as exc:
        raise RouteError(f"{path}: not a valid GPX or GeoJSON file ({exc})") from None


def _parse_gpx(data: bytes, path: str) -> Route:
    _check_no_dtd(data, path)
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise RouteError(f"{path}: not a valid GPX or GeoJSON file ({exc})") from None
    if _local(root.tag) != "gpx":
        raise RouteError(f"{path}: the root element is <{_local(root.tag)}>, not <gpx>")

    name = ""
    for meta in _children(root, "metadata"):
        name = _child_text(meta, "name") or name

    raw = []  # (elem) in order
    for trk in _children(root, "trk"):
        name = name or (_child_text(trk, "name") or "")
        for seg in _children(trk, "trkseg"):
            raw.extend(_children(seg, "trkpt"))
    if not raw:
        for rte in _children(root, "rte"):
            name = name or (_child_text(rte, "name") or "")
            raw.extend(_children(rte, "rtept"))
    if not raw:
        raise RouteError(f"{path}: no track points (<trkpt>) or route points (<rtept>) found")

    points: List[TrackPoint] = []
    point_tags: List[Optional[Tags]] = []
    seen_tags: List[bool] = []
    for pt in raw:
        lat = _coord(pt.get("lat"), "lat", path)
        lon = _coord(pt.get("lon"), "lon", path)
        points.append(TrackPoint(lat, lon, _ele(_child_text(pt, "ele"))))
        found = False
        tags: Optional[Tags] = None
        for ext in _children(pt, "extensions"):
            for el in ext.iter():
                if _local(el.tag) == "waytags":
                    found = True
                    tags = parse_waytags(el.text or "") or None
                    break
            if found:
                break
        point_tags.append(tags)
        seen_tags.append(found)

    seg_tags: List[Optional[Tags]] = []
    current: Optional[Tags] = None
    for i in range(len(points) - 1):
        if seen_tags[i]:
            current = point_tags[i]
        seg_tags.append(current)

    # Waypoints (<wpt>) are not used by any command, so they are not read.
    return Route(name or os.path.basename(path), points, seg_tags, path)


def _parse_geojson(data: bytes, path: str) -> Route:
    try:
        doc = load_json(data.decode("utf-8-sig"))
    except RecursionError:
        raise RouteError(f"{path}: not valid JSON (nested too deeply)") from None
    except (UnicodeDecodeError, ValueError) as exc:
        raise RouteError(f"{path}: not valid JSON ({exc})") from None
    if isinstance(doc, dict) and doc.get("type") == "FeatureCollection":
        features = doc.get("features") or []
    elif isinstance(doc, dict) and doc.get("type") == "Feature":
        features = [doc]
    else:
        raise RouteError(f"{path}: expected a GeoJSON Feature or FeatureCollection")
    if not isinstance(features, list):
        raise RouteError(f"{path}: 'features' is not a list")

    line = None
    for feat in features:  # the first line feature is the route; Point features are not used
        if not isinstance(feat, dict):
            continue
        geom = feat.get("geometry") or {}
        props = feat.get("properties") or {}
        gtype = geom.get("type") if isinstance(geom, dict) else None
        if gtype in ("LineString", "MultiLineString"):
            line = (geom, props if isinstance(props, dict) else {})
            break
    if line is None:
        raise RouteError(f"{path}: no LineString feature found")
    geom, props = line
    coords = geom.get("coordinates") or []
    if not isinstance(coords, list):
        raise RouteError(f"{path}: the LineString coordinates are not a list")
    if geom["type"] == "MultiLineString":
        coords = [c for part in coords if isinstance(part, list) for c in part]
    points = []
    for c in coords:
        if not isinstance(c, list) or len(c) < 2:
            raise RouteError(f"{path}: malformed coordinate {c!r}")
        ele = _ele(_num(c[2])) if len(c) >= 3 else None
        points.append(TrackPoint(_coord(_num(c[1]), "lat", path), _coord(_num(c[0]), "lon", path), ele))
    if len(points) < 2:
        raise RouteError(f"{path}: the route has fewer than two points")

    seg_tags: List[Optional[Tags]] = [None] * (len(points) - 1)
    messages = props.get("messages")
    if isinstance(messages, list) and len(messages) > 1:
        _apply_messages(points, seg_tags, messages, path)
    name = props.get("name") or os.path.basename(path)
    return Route(str(name), points, seg_tags, path)


def _num(value) -> Optional[str]:
    """Normalize a JSON number or numeric string for _coord/_ele."""
    if isinstance(value, bool) or value is None:
        return None
    return str(value)


def _apply_messages(points: List[TrackPoint], seg_tags: list, messages: list, path: str) -> None:
    header = messages[0]
    if not isinstance(header, list):
        raise RouteError(f"{path}: the messages table has no header row")
    cols = {str(h).strip().lower(): i for i, h in enumerate(header)}
    if "waytags" not in cols or "distance" not in cols:
        raise RouteError(f"{path}: the messages table needs Distance and WayTags columns")
    i_tags, i_dist = cols["waytags"], cols["distance"]
    i_lon, i_lat = cols.get("longitude"), cols.get("latitude")

    cum = cumulative_m([(p.lat, p.lon) for p in points])
    n = len(points)
    prev = 0
    msg_cum = 0.0
    use_coords = i_lon is not None and i_lat is not None
    last_tags: Optional[Tags] = None
    for row_no, row in enumerate(messages[1:], start=2):
        if not isinstance(row, list) or len(row) <= max(i_tags, i_dist):
            raise RouteError(f"{path}: messages row {row_no} is too short")
        try:
            dist = float(row[i_dist])
        except (TypeError, ValueError, OverflowError):  # OverflowError: a huge JSON integer
            dist = math.nan
        if not math.isfinite(dist):
            raise RouteError(f"{path}: messages row {row_no} has a non-numeric Distance")
        msg_cum += max(dist, 0.0)
        tags = parse_waytags(str(row[i_tags])) or None
        end = None
        if use_coords:
            end = _match_forward(points, row, i_lat, i_lon, prev + (1 if dist > 0 else 0))
            if end is None:
                use_coords = False  # coordinates do not line up; rely on distances
        if end is None:
            end = bisect.bisect_left(cum, msg_cum - 0.5)
            end = min(max(end, prev), n - 1)
        for s in range(prev, end):
            seg_tags[s] = tags
        prev = end
        last_tags = tags
        if prev >= n - 1:
            break
    # Distances in the table are rounded per link, so a few meters can be left
    # over at the end; give them the last stretch's tags.
    if 0 < prev < n - 1 and cum[-1] - cum[prev] <= max(25.0, 0.01 * cum[-1]):
        for s in range(prev, n - 1):
            seg_tags[s] = last_tags


def _match_forward(points: List[TrackPoint], row: list, i_lat: int, i_lon: int, start: int) -> Optional[int]:
    try:
        lat = float(row[i_lat]) / 1e6
        lon = float(row[i_lon]) / 1e6
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    tol = 5e-6  # about half a meter
    for j in range(start, len(points)):
        p = points[j]
        if abs(p.lat - lat) <= tol and abs(p.lon - lon) <= tol:
            return j
    return None


def _xml_clean(text: str) -> str:
    """``text`` without the characters XML 1.0 does not allow."""
    return "".join(
        c for c in text
        if c in "\t\n\r" or ("\x20" <= c <= "\ud7ff") or ("\ue000" <= c <= "\ufffd") or c >= "\U00010000"
    )


def _xml_safe(text: str) -> str:
    """``text`` cleaned and escaped for element content."""
    return escape(_xml_clean(text))


def route_gpx_text(route: Route, name: str, creator: str = "route_planner") -> str:
    """GPX 1.1 for a route, with elevation and way tags (in the ``waytags`` extension this tool reads)."""
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<gpx version="1.1" creator={quoteattr(_xml_clean(creator))} xmlns="http://www.topografix.com/GPX/1/1">',
        f"<metadata><name>{_xml_safe(name)}</name></metadata>",
        f"<trk><name>{_xml_safe(name)}</name><trkseg>",
    ]
    prev: object = object()
    last = len(route.points) - 1
    for i, p in enumerate(route.points):
        ext = ""
        if i < last:
            tags = route.seg_tags[i] if i < len(route.seg_tags) else None
            if tags != prev:
                ext = f"<extensions><waytags>{_xml_safe(format_waytags(tags))}</waytags></extensions>"
                prev = tags
        ele = f"<ele>{p.ele:.1f}</ele>" if p.ele is not None else ""
        lines.append(f'<trkpt lat="{p.lat:.6f}" lon="{p.lon:.6f}">{ele}{ext}</trkpt>')
    lines.append("</trkseg></trk>")
    lines.append("</gpx>")
    return "\n".join(lines) + "\n"
