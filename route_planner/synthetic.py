"""Synthetic example routes and rides, generated in code.

Everything here is made up. The routes sit around a made-up point in the open
Atlantic Ocean, near 0.2 N 0.3 E, hundreds of kilometers from any land, so no
real trail or road is described. The rides are invented numbers drawn from a
known pace model plus noise, so a fit can be checked against the truth.

The output is deterministic: the same code writes byte-identical files.
"""

from __future__ import annotations

import json
import math
import os
import random
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple
from xml.sax.saxutils import escape

from .fileio import atomic_write_text
from .geo import LocalProjection, RouteError
from .gpx import format_waytags

ORIGIN = (0.20, 0.30)  # open ocean; see the module docstring
# The pace model the invented rides are drawn from: round numbers chosen for
# the example.
TRUE_A = 5.0  # minutes per mile on the flat
TRUE_B = 2.5  # minutes per 100 ft climbed
RIDE_NOISE = 0.06  # each ride's time is off the model by up to this share
ELE_NOISE_M = 1.0  # +/- uniform noise added to every elevation

Tags = Dict[str, str]
Stretches = Sequence[Tuple[float, float, Optional[Tags]]]  # (from_fraction, to_fraction, tags)

LOOP_TAGS: Stretches = (
    (0.00, 0.06, {"highway": "residential", "surface": "asphalt"}),
    (0.06, 0.12, {"highway": "unclassified"}),
    (0.12, 0.30, {"highway": "track", "tracktype": "grade2", "surface": "gravel"}),
    (0.30, 0.38, {"highway": "path", "surface": "dirt", "mtb:scale": "1"}),
    (0.38, 0.41, {"highway": "path", "surface": "rock", "mtb:scale": "2", "smoothness": "very_bad"}),
    (0.41, 0.55, {"highway": "track", "tracktype": "grade3", "surface": "compacted"}),
    (0.55, 0.60, None),
    (0.60, 0.80, {"highway": "track", "surface": "fine_gravel"}),
    (0.80, 0.92, {"highway": "tertiary", "surface": "asphalt"}),
    (0.92, 1.00, {"highway": "residential", "surface": "asphalt"}),
)
ROUTED_TAGS: Stretches = (
    (0.00, 0.06, {"highway": "residential", "surface": "asphalt"}),
    (0.06, 0.12, {"highway": "unclassified"}),
    (0.12, 0.30, {"highway": "track", "tracktype": "grade2", "surface": "gravel"}),
    (0.30, 0.345, {"highway": "path", "surface": "dirt", "mtb:scale": "1"}),
    (0.345, 0.435, {"highway": "track", "tracktype": "grade2", "surface": "gravel"}),
    (0.435, 0.55, {"highway": "track", "tracktype": "grade3", "surface": "compacted"}),
    (0.55, 0.60, {"highway": "track", "tracktype": "grade3"}),
    (0.60, 0.80, {"highway": "track", "surface": "fine_gravel"}),
    (0.80, 0.92, {"highway": "tertiary", "surface": "asphalt"}),
    (0.92, 1.00, {"highway": "residential", "surface": "asphalt"}),
)
DETOUR = (0.345, 0.435, 450.0)  # the router's way round the rough section: from, to, bulge in meters
OUT_AND_BACK_TAGS: Stretches = (
    (0.0, 800.0, {"highway": "residential", "surface": "asphalt"}),
    (800.0, 6400.0, {"highway": "track", "tracktype": "grade2", "surface": "gravel"}),
    (6400.0, 7600.0, {"highway": "track", "tracktype": "grade3", "surface": "compacted", "smoothness": "intermediate"}),
    (7600.0, 1e9, {"highway": "path", "surface": "dirt", "mtb:scale": "0", "bicycle": "designated"}),
)
OUT_AND_BACK_M = 9650.0

# Invented rides: (name, miles, feet climbed). Round numbers spread over
# flat and hilly so the fit can tell distance from climbing.
RIDES = (
    ("Ride 1", 8.0, 100),
    ("Ride 2", 10.0, 600),
    ("Ride 3", 12.0, 1200),
    ("Ride 4", 15.0, 300),
    ("Ride 5", 18.0, 1500),
    ("Ride 6", 20.0, 500),
    ("Ride 7", 22.0, 2000),
    ("Ride 8", 25.0, 900),
    ("Ride 9", 28.0, 2500),
    ("Ride 10", 30.0, 400),
    ("Ride 11", 32.0, 1800),
    ("Ride 12", 35.0, 3000),
)


def smoothstep(x: float) -> float:
    x = 0.0 if x < 0 else (1.0 if x > 1 else x)
    return x * x * (3 - 2 * x)


def loop_elevation(f: float) -> float:
    """Noise-free elevation in meters at fraction ``f`` of the loop."""
    e = 400.0
    e += 260.0 * smoothstep((f - 0.10) / 0.15)  # main climb, about 6%
    e += 18.0 * math.sin(2 * math.pi * (f - 0.25) / 0.05) * (0.25 <= f <= 0.40)  # rolling section
    e -= 200.0 * smoothstep((f - 0.40) / 0.15)
    e += 90.0 * smoothstep((f - 0.55) / 0.15)
    e -= 150.0 * smoothstep((f - 0.72) / 0.25)
    return e


def out_and_back_elevation(s: float) -> float:
    """Noise-free elevation in meters at ``s`` meters out from the start."""
    return (
        300.0
        + 60.0 * smoothstep((s - 1000.0) / 5000.0)
        + 70.0 * smoothstep((s - 6500.0) / 1000.0)
        + 8.0 * math.sin(s / 400.0)
    )


def _loop_xy(t: float) -> Tuple[float, float]:
    r = 1 + 0.05 * math.sin(6 * 2 * math.pi * t) + 0.03 * math.sin(11 * 2 * math.pi * t + 1)
    return 5500.0 * r * math.sin(2 * math.pi * t), 3500.0 - 3500.0 * r * math.cos(2 * math.pi * t)


def _dense(fn: Callable[[float], Tuple[float, float]], n: int) -> List[Tuple[float, float]]:
    return [fn(i / n) for i in range(n + 1)]


def _cum(line: Sequence[Tuple[float, float]]) -> List[float]:
    out = [0.0]
    for (x1, y1), (x2, y2) in zip(line, line[1:]):
        out.append(out[-1] + math.hypot(x2 - x1, y2 - y1))
    return out


def _at(line, cum, s):
    """Point at distance ``s`` along a dense line (linear interpolation)."""
    lo, hi = 0, len(cum) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if cum[mid] <= s:
            lo = mid
        else:
            hi = mid
    a, b = cum[lo], cum[hi]
    t = (s - a) / (b - a) if b > a else 0.0
    (x1, y1), (x2, y2) = line[lo], line[hi]
    return x1 + t * (x2 - x1), y1 + t * (y2 - y1)


def _irregular(total: float, rng: random.Random, lo: float, hi: float) -> List[float]:
    out = [0.0]
    while out[-1] + hi < total:
        out.append(out[-1] + lo + (hi - lo) * rng.random())
    out.append(total)
    return out


def _tags_at(stretches: Stretches, x: float) -> Optional[Tags]:
    for a, b, tags in stretches:
        if a <= x < b:
            return tags
    return stretches[-1][2]


@dataclass
class SyntheticRoute:
    name: str
    latlons: List[Tuple[float, float]]
    ele: List[float]  # with noise, as written to the file
    true_ele: List[float]  # noise-free
    seg_tags: List[Optional[Tags]]


def example_loop(seed: int = 7) -> SyntheticRoute:
    rng = random.Random(seed)
    proj = LocalProjection(*ORIGIN)
    line = _dense(_loop_xy, 20000)
    cum = _cum(line)
    total = cum[-1]
    ds = _irregular(total, rng, 12.0, 40.0)
    pts = [_at(line, cum, s) for s in ds]
    true_ele = [loop_elevation(s / total) for s in ds]
    ele = [e + ELE_NOISE_M * (2 * rng.random() - 1) for e in true_ele]
    seg_tags = [_tags_at(LOOP_TAGS, (a + b) / 2 / total) for a, b in zip(ds, ds[1:])]
    pts[-1] = pts[0]  # close the loop exactly
    latlons = [proj.to_latlon(x, y) for x, y in pts]
    return SyntheticRoute("Example loop (synthetic)", latlons, ele, true_ele, seg_tags)


def example_loop_routed(seed: int = 11) -> SyntheticRoute:
    """The loop as a router might return it: denser points, and a detour
    round the rough section (the plan's fractions 0.38 to 0.41)."""
    rng = random.Random(seed)
    proj = LocalProjection(*ORIGIN)
    base = _dense(_loop_xy, 20000)
    cum = _cum(base)
    total = cum[-1]
    f0, f1, bulge = DETOUR
    cx, cy = 0.0, 3500.0
    bent = []
    for (x, y), s in zip(base, cum):
        f = s / total
        if f0 < f < f1:
            k = math.sin(math.pi * (f - f0) / (f1 - f0)) ** 2
            dx, dy = x - cx, y - cy
            r = math.hypot(dx, dy)
            x, y = x + bulge * k * dx / r, y + bulge * k * dy / r
        bent.append((x, y))
    cum2 = _cum(bent)
    total2 = cum2[-1]
    ds = _irregular(total2, rng, 6.0, 18.0)
    pts = [_at(bent, cum2, s) for s in ds]
    # Fractions of the plan, for elevation and tags: map routed distance back
    # through the dense index so the detour lines up with the plan.
    fr = []
    j = 0
    for s in ds:
        while j < len(cum2) - 2 and cum2[j + 1] < s:
            j += 1
        fr.append(cum[j] / total)
    true_ele = [loop_elevation(f) + (25.0 * math.sin(math.pi * (f - f0) / (f1 - f0)) if f0 < f < f1 else 0.0) for f in fr]
    ele = [round(e * 4) / 4 for e in true_ele]  # BRouter reports quarter meters
    seg_tags = [_tags_at(ROUTED_TAGS, (a + b) / 2) for a, b in zip(fr, fr[1:])]
    pts[-1] = pts[0]
    latlons = [proj.to_latlon(x, y) for x, y in pts]
    return SyntheticRoute("Example loop, routed (synthetic)", latlons, ele, true_ele, seg_tags)


def example_out_and_back(seed: int = 5) -> SyntheticRoute:
    rng = random.Random(seed)
    proj = LocalProjection(*ORIGIN)
    heading = math.radians(40.0)
    ux, uy = math.cos(heading), math.sin(heading)
    nx, ny = -uy, ux

    def out_xy(t: float) -> Tuple[float, float]:
        s = t * OUT_AND_BACK_M
        w = 150.0 * math.sin(s / 700.0) + 60.0 * math.sin(s / 230.0)
        return -1500.0 + s * ux + w * nx, -2500.0 + s * uy + w * ny

    line = _dense(out_xy, 8000)
    cum = _cum(line)
    along = [OUT_AND_BACK_M * i / 8000 for i in range(8001)]  # parameter distance at each dense point
    ds = _irregular(cum[-1], rng, 12.0, 40.0)
    out_pts = [_at(line, cum, s) for s in ds]
    out_s = [_param_at(cum, along, s) for s in ds]
    pts = out_pts + out_pts[-2::-1]
    s_all = out_s + out_s[-2::-1]
    true_ele = [out_and_back_elevation(s) for s in s_all]
    ele = [e + ELE_NOISE_M * (2 * rng.random() - 1) for e in true_ele]
    seg_tags = [_tags_at(OUT_AND_BACK_TAGS, (a + b) / 2) for a, b in zip(s_all, s_all[1:])]
    latlons = [proj.to_latlon(x, y) for x, y in pts]
    return SyntheticRoute("Example out-and-back (synthetic)", latlons, ele, true_ele, seg_tags)


def _param_at(cum: Sequence[float], along: Sequence[float], s: float) -> float:
    lo, hi = 0, len(cum) - 1
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if cum[mid] <= s:
            lo = mid
        else:
            hi = mid
    a, b = cum[lo], cum[hi]
    t = (s - a) / (b - a) if b > a else 0.0
    return along[lo] + t * (along[hi] - along[lo])


def reference_rides(seed: int = 3) -> List[Tuple[str, float, int, int]]:
    """Invented rides: (name, miles, feet climbed, moving minutes)."""
    rng = random.Random(seed)
    out = []
    for name, mi, ft in RIDES:
        minutes = (TRUE_A * mi + TRUE_B * ft / 100.0) * (1 + RIDE_NOISE * (2 * rng.random() - 1))
        out.append((name, mi, ft, int(round(minutes))))
    return out


# --- file writers -----------------------------------------------------------

_GPX_NOTE = (
    "<!-- Synthetic example generated by route_planner. The coordinates are a made-up "
    "route around 0.2 N 0.3 E in the open Atlantic Ocean, not a real place. -->"
)


def gpx_text(route: SyntheticRoute) -> str:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        _GPX_NOTE,
        '<gpx version="1.1" creator="route_planner synthetic example" xmlns="http://www.topografix.com/GPX/1/1">',
        f"<metadata><name>{escape(route.name)}</name></metadata>",
        f'<wpt lat="{route.latlons[0][0]:.6f}" lon="{route.latlons[0][1]:.6f}"><name>Start</name></wpt>',
        f"<trk><name>{escape(route.name)}</name><trkseg>",
    ]
    prev: object = object()
    n = len(route.latlons)
    for i, ((lat, lon), e) in enumerate(zip(route.latlons, route.ele)):
        tags = route.seg_tags[i] if i < n - 1 else None
        ext = ""
        if i < n - 1 and tags != prev:
            ext = f"<extensions><waytags>{escape(format_waytags(tags))}</waytags></extensions>"
            prev = tags
        lines.append(f'<trkpt lat="{lat:.6f}" lon="{lon:.6f}"><ele>{e:.1f}</ele>{ext}</trkpt>')
    lines.append("</trkseg></trk>")
    lines.append("</gpx>")
    return "\n".join(lines) + "\n"


def geojson_text(route: SyntheticRoute) -> str:
    """GeoJSON in the shape of BRouter's export, with a messages table.

    Only Longitude, Latitude, Elevation, Distance and WayTags carry data; the
    cost, time and energy columns are zero.
    """
    micro = [(int(round(lon * 1e6)), int(round(lat * 1e6))) for lat, lon in route.latlons]
    header = [
        "Longitude", "Latitude", "Elevation", "Distance", "CostPerKm", "ElevCost",
        "TurnCost", "NodeCost", "InitialCost", "WayTags", "NodeTags", "Time", "Energy",
    ]
    rows = []
    proj = LocalProjection(*ORIGIN)
    xy = [proj.to_xy(lat, lon) for lat, lon in route.latlons]
    seg_len = [math.hypot(x2 - x1, y2 - y1) for (x1, y1), (x2, y2) in zip(xy, xy[1:])]
    i = 0
    n = len(route.seg_tags)
    while i < n:
        j = i
        while j + 1 < n and route.seg_tags[j + 1] == route.seg_tags[i]:
            j += 1
        dist = sum(seg_len[i : j + 1])
        lon_u, lat_u = micro[j + 1]
        rows.append(
            [str(lon_u), str(lat_u), str(int(route.ele[j + 1])), str(int(round(dist))), "0", "0",
             "0", "0", "0", format_waytags(route.seg_tags[i]), "", "0", "0"]
        )
        i = j + 1

    coords = ",\n".join(
        f"        [{lon_u / 1e6:.6f}, {lat_u / 1e6:.6f}, {e:.2f}]" for (lon_u, lat_u), e in zip(micro, route.ele)
    )
    msg = ",\n".join("          " + json.dumps(r) for r in [header] + rows)
    length = int(round(sum(seg_len)))
    return (
        "{\n"
        '  "type": "FeatureCollection",\n'
        '  "features": [\n'
        "    {\n"
        '      "type": "Feature",\n'
        '      "properties": {\n'
        '        "creator": "route_planner synthetic example (BRouter-style messages)",\n'
        f'        "name": {json.dumps(route.name)},\n'
        '        "note": "Synthetic route around 0.2 N 0.3 E in the open Atlantic Ocean, not a real place.",\n'
        f'        "track-length": "{length}",\n'
        '        "messages": [\n'
        f"{msg}\n"
        "        ]\n"
        "      },\n"
        '      "geometry": {\n'
        '        "type": "LineString",\n'
        '        "coordinates": [\n'
        f"{coords}\n"
        "        ]\n"
        "      }\n"
        "    }\n"
        "  ]\n"
        "}\n"
    )


def rides_csv_text() -> str:
    lines = [
        "# Invented reference rides for the example (not real rides).",
        f"# Generated from minutes = {TRUE_A:.1f} x miles + {TRUE_B:.1f} x (feet / 100), "
        f"with up to {100 * RIDE_NOISE:g}% noise.",
        "name,miles,climb_ft,minutes",
    ]
    for name, mi, ft, minutes in reference_rides():
        lines.append(f"{name},{mi:.1f},{ft},{minutes}")
    return "\n".join(lines) + "\n"


EXAMPLE_FILES = (
    "example-loop.gpx",
    "example-loop-routed.geojson",
    "example-out-and-back.gpx",
    "reference-rides.csv",
)


def example_texts() -> Dict[str, str]:
    return {
        "example-loop.gpx": gpx_text(example_loop()),
        "example-loop-routed.geojson": geojson_text(example_loop_routed()),
        "example-out-and-back.gpx": gpx_text(example_out_and_back()),
        "reference-rides.csv": rides_csv_text(),
    }


def true_climbs_ft() -> Dict[str, float]:
    """Climbing of the noise-free profiles, to check the smoothing against."""
    out = {}
    for name, route in (("example-loop.gpx", example_loop()), ("example-out-and-back.gpx", example_out_and_back())):
        gain = sum(max(0.0, b - a) for a, b in zip(route.true_ele, route.true_ele[1:]))
        out[name] = gain / 0.3048
    return out


def write_examples(directory: str, overwrite: bool = False) -> List[str]:
    """Write the example files into ``directory``, creating it if needed.

    A file of the same name that is already there is never replaced unless
    ``overwrite`` is true, so pointing this at a folder of real routes cannot
    silently destroy them. Raises RouteError for that case and OSError if the
    folder cannot be written.
    """
    texts = example_texts()
    if not overwrite:
        existing = [name for name in texts if os.path.lexists(os.path.join(directory, name))]
        if existing:
            raise RouteError(
                f"{directory} already has {', '.join(existing)}; choose an empty folder, "
                "or add --force to overwrite them"
            )
    os.makedirs(directory, exist_ok=True)
    written = []
    for name, text in texts.items():
        path = os.path.join(directory, name)
        atomic_write_text(path, text)
        written.append(path)
    return written
