"""Find rides around a start point.

``find`` builds waypoints for a ride of the requested length in each of
several directions, asks a BRouter server to route each one, then measures,
screens and ranks the answers with the same code the other commands use.

Waypoints. A loop is a square inscribed in a circle that passes through the
start, with the circle's center in the chosen direction; the router visits the
three other corners clockwise and returns. An out-and-back has one turnaround
point in the chosen direction. Roads are longer than straight lines, so the
straight-line length is the target divided by a detour factor. The first
direction guesses the factor; every later one uses the median factor of the
answers so far, and a direction whose answer misses the target by more than
the tolerance is asked once more, rescaled by its own factor.

This is the only module that uses the network. It sends the waypoints it
builds, and nothing else, to the one server it is given.
"""

from __future__ import annotations

import http.client
import math
import socket
import statistics
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple

from . import __version__
from .compare import SegmentIndex, Shape, route_shape, sample_line
from .elevation import summarize
from .geo import LocalProjection, RouteError, haversine_m
from .gpx import Route, route_from_bytes
from .links import DEFAULT_SERVER, brouter_api_url
from .surface import UNSCREENED_SHARE, Limits, ScreenResult, screen


@dataclass(frozen=True)
class Kind:
    name: str
    profile: str  # BRouter profile on the public server
    prefer: Optional[str]  # surface class ranked by its share, or None
    describe: str


KINDS = {
    "gravel": Kind("gravel", "gravel", "gravel", "gravel roads and tracks"),
    "road": Kind("road", "fastbike", "paved", "paved roads"),
    "trail": Kind("trail", "mtb", "trail", "trails and paths"),
    "mixed": Kind("mixed", "trekking", None, "any surface"),
}
SHAPES = ("loop", "out-and-back")
COMPASS = ("N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW")

FIRST_GUESS_FACTOR = 1.3  # routed length over the straight lines between the waypoints
MIN_FACTOR, MAX_FACTOR = 1.0, 4.0  # a factor outside this range is not used to rescale
DEFAULT_TOLERANCE = 0.15  # a ride within this share of the target counts as the right length
DEFAULT_DIRECTIONS = 8
MAX_DIRECTIONS = 16
DEFAULT_MAX_REQUESTS = 20
MAX_REQUESTS = 40
DEFAULT_PAUSE_S = 1.0  # between requests, to go easy on a shared server
TIMEOUT_S = 60.0
MAX_ANSWER_BYTES = 20 * 1024 * 1024
MIN_TARGET_M = 3_000.0
MAX_TARGET_M = 300_000.0
NEAR_START_M = 5_000.0  # an answer must start and end this close to the start point
DUPLICATE_THRESHOLD_M = 50.0
DUPLICATE_SHARE = 0.8  # two rides that share this much of their length both ways are the same ride
DUPLICATE_STEP_M = 25.0  # sample spacing for that check
USER_AGENT = f"gravel-route-planner/{__version__}"

Fetch = Callable[[str], bytes]


class NetworkError(RouteError):
    """The server could not be reached at all; the search stops."""


class AnswerError(RouteError):
    """The server answered, but not with a usable route; that direction is skipped."""


def compass(heading_deg: float) -> str:
    return COMPASS[int((heading_deg % 360.0) / 22.5 + 0.5) % 16]


def headings(directions: int) -> List[float]:
    if not 1 <= directions <= MAX_DIRECTIONS:
        raise RouteError(f"directions must be 1 to {MAX_DIRECTIONS}")
    return [360.0 * k / directions for k in range(directions)]


def _offset(x: float, y: float, bearing_deg: float, dist_m: float) -> Tuple[float, float]:
    b = math.radians(bearing_deg)
    return x + dist_m * math.sin(b), y + dist_m * math.cos(b)


def loop_waypoints(start: Tuple[float, float], heading_deg: float, straight_m: float) -> List[Tuple[float, float]]:
    """Start, the three other corners of a square of perimeter ``straight_m`` (clockwise), start."""
    proj = LocalProjection(*start)
    r = straight_m / (4.0 * math.sqrt(2.0))  # a square inscribed in a circle of radius r has perimeter 4 r sqrt 2
    cx, cy = _offset(0.0, 0.0, heading_deg, r)
    back = heading_deg + 180.0  # bearing from the center to the start
    corners = [proj.to_latlon(*_offset(cx, cy, back + turn, r)) for turn in (90.0, 180.0, 270.0)]
    return [start] + corners + [start]


def out_and_back_waypoints(start: Tuple[float, float], heading_deg: float, straight_m: float) -> List[Tuple[float, float]]:
    """Start, a turnaround ``straight_m / 2`` away in the given direction, start."""
    proj = LocalProjection(*start)
    turn = proj.to_latlon(*_offset(0.0, 0.0, heading_deg, straight_m / 2.0))
    return [start, turn, start]


def waypoints(shape: str, start: Tuple[float, float], heading_deg: float, straight_m: float) -> List[Tuple[float, float]]:
    if shape == "loop":
        return loop_waypoints(start, heading_deg, straight_m)
    if shape == "out-and-back":
        return out_and_back_waypoints(start, heading_deg, straight_m)
    raise RouteError(f"shape must be one of {', '.join(SHAPES)}")


# --- talking to the server ----------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects, so requests only ever go to the server that was given."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102 (urllib's signature)
        raise NetworkError(
            f"the server redirected the request (HTTP {code}); give the address it redirects to "
            "with --server-base if you trust it"
        )


def _snippet(data: bytes, limit: int = 200) -> str:
    text = " ".join(data.decode("utf-8", "replace").split())
    return text[:limit] + ("..." if len(text) > limit else "")


def http_fetch(url: str, timeout: float = TIMEOUT_S, limit: int = MAX_ANSWER_BYTES) -> bytes:
    """GET ``url`` (http or https only) and return at most ``limit`` bytes of the answer."""
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
    except ValueError as exc:
        raise NetworkError(f"invalid server address ({exc})") from None
    if parts.scheme not in ("http", "https") or not host:
        raise NetworkError(f"only http and https server addresses are supported, not {url!r}")
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/geo+json, application/json"})
    try:
        with opener.open(request, timeout=timeout) as answer:
            data = answer.read(limit + 1)
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(4096)
        except (OSError, http.client.HTTPException):
            body = b""
        detail = _snippet(body) or str(exc.reason)
        raise AnswerError(f"the server answered HTTP {exc.code}: {detail}") from None
    except urllib.error.URLError as exc:
        raise NetworkError(f"cannot reach {host}: {exc.reason}") from None
    except (socket.timeout, TimeoutError):
        raise NetworkError(f"{host} did not answer within {timeout:g} seconds") from None
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise NetworkError(f"cannot reach {host}: {exc}") from None
    if len(data) > limit:
        raise AnswerError(f"the answer is larger than {limit // (1024 * 1024)} MB")
    return data


# --- the search ---------------------------------------------------------------


@dataclass
class Ride:
    direction: str
    heading_deg: float
    waypoints: List[Tuple[float, float]]
    route: Route
    distance_m: float
    gain_m: Optional[float]
    shape: Shape
    screen: ScreenResult
    prefer_share: float
    within_tolerance: bool
    attempts: int
    rank: int = 0
    duplicate_of: Optional[int] = None  # rank of the listed ride this one repeats

    @property
    def mostly_unscreened(self) -> bool:
        total = self.screen.total_m or 1.0
        return self.screen.untagged_m / total > UNSCREENED_SHARE

    @property
    def needs_attention(self) -> bool:
        return bool(self.screen.flagged) or self.mostly_unscreened


@dataclass
class Skipped:
    direction: str
    reason: str


@dataclass
class SearchResult:
    start: Tuple[float, float]
    target_m: float
    kind: Kind
    shape: str
    profile: str
    server: str
    directions: int
    tolerance: float
    requests: int = 0
    rides: List[Ride] = field(default_factory=list)  # ranked; duplicates carry duplicate_of
    failed: List[Skipped] = field(default_factory=list)
    not_tried: List[str] = field(default_factory=list)
    stopped: Optional[str] = None  # why the search stopped early, if the server went away part-way

    @property
    def listed(self) -> List[Ride]:
        return [r for r in self.rides if r.duplicate_of is None]

    @property
    def duplicates(self) -> List[Ride]:
        return [r for r in self.rides if r.duplicate_of is not None]


def first_requests(start, target_m, shape, directions, profile, server) -> List[Tuple[str, List[Tuple[float, float]], str]]:
    """(direction, waypoints, request URL) of the first request for each direction, without sending any."""
    out = []
    for h in headings(directions):
        pts = waypoints(shape, start, h, target_m / FIRST_GUESS_FACTOR)
        out.append((compass(h), pts, brouter_api_url(pts, profile, server)))
    return out


def check_target(target_m: float) -> None:
    if not (math.isfinite(target_m) and MIN_TARGET_M <= target_m <= MAX_TARGET_M):
        raise RouteError(
            f"the ride length must be {MIN_TARGET_M / 1609.344:.0f} to {MAX_TARGET_M / 1609.344:.0f} miles"
        )


def search(
    start: Tuple[float, float],
    target_m: float,
    kind: Kind,
    shape: str = "loop",
    directions: int = DEFAULT_DIRECTIONS,
    limits: Optional[Limits] = None,
    fetch: Optional[Fetch] = None,
    server: str = DEFAULT_SERVER,
    profile: Optional[str] = None,
    max_requests: int = DEFAULT_MAX_REQUESTS,
    tolerance: float = DEFAULT_TOLERANCE,
    pause_s: float = DEFAULT_PAUSE_S,
    sleep: Optional[Callable[[float], None]] = None,
) -> SearchResult:
    """Ask the server for one ride per direction, then measure, screen and rank them.

    ``fetch`` and ``sleep`` default to ``http_fetch`` and ``time.sleep``; the tests pass stand-ins.
    """
    fetch = fetch or http_fetch
    sleep = sleep or time.sleep
    check_target(target_m)
    if shape not in SHAPES:
        raise RouteError(f"shape must be one of {', '.join(SHAPES)}")
    if not 1 <= max_requests <= MAX_REQUESTS:
        raise RouteError(f"the request limit must be 1 to {MAX_REQUESTS}")
    if not (math.isfinite(tolerance) and 0 < tolerance < 1):
        raise RouteError("the distance tolerance must be between 0 and 100%")
    limits = limits or Limits()
    limits.validate()
    profile = profile or kind.profile
    brouter_api_url([start, start], profile, server)  # checks the profile name and server address before any request
    result = SearchResult(start, target_m, kind, shape, profile, server, directions, tolerance)
    factors: List[float] = []
    todo = headings(directions)

    def ask(pts) -> Route:
        if result.requests:
            sleep(pause_s)
        result.requests += 1
        data = fetch(brouter_api_url(pts, profile, server))
        if not data.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"{"):
            raise AnswerError(f"the server did not send GeoJSON: {_snippet(data)}")
        route = route_from_bytes(data, "the server's answer")
        for end in (route.points[0], route.points[-1]):
            if haversine_m(start[0], start[1], end.lat, end.lon) > NEAR_START_M:
                raise AnswerError(f"the answer does not start and end within {NEAR_START_M / 1000:g} km of the start")
        return route

    for i, h in enumerate(todo):
        name = compass(h)
        if result.requests >= max_requests:
            result.not_tried.append(name)
            continue
        factor = statistics.median(factors) if factors else FIRST_GUESS_FACTOR
        best: Optional[Tuple[float, List[Tuple[float, float]], Route]] = None
        attempts = 0
        try:
            while True:
                straight = target_m / factor
                pts = waypoints(shape, start, h, straight)
                route = ask(pts)
                attempts += 1
                got = route.length_m()
                miss = abs(got / target_m - 1.0)
                if best is None or miss < best[0]:
                    best = (miss, pts, route)
                observed = got / straight
                if MIN_FACTOR <= observed <= MAX_FACTOR:
                    factors.append(observed)
                directions_left = len(todo) - i - 1
                can_retry = attempts == 1 and result.requests + directions_left < max_requests
                if miss <= tolerance or not can_retry or not MIN_FACTOR <= observed <= MAX_FACTOR:
                    break
                factor = observed
        except NetworkError as exc:
            if not result.rides and best is None:
                raise
            # The server stopped answering part-way: keep the rides found so far and say so.
            result.stopped = str(exc)
            if best is None:
                result.not_tried.append(name)
            else:
                result.rides.append(_measure(name, h, best[1], best[2], kind, limits, target_m, tolerance, attempts))
            result.not_tried.extend(compass(x) for x in todo[i + 1 :])
            break
        except RouteError as exc:
            if best is None:
                result.failed.append(Skipped(name, str(exc)))
                continue
        assert best is not None
        result.rides.append(_measure(name, h, best[1], best[2], kind, limits, target_m, tolerance, attempts))

    if not result.rides:
        reasons = "; ".join(f"{s.direction}: {s.reason}" for s in result.failed) or "no direction was tried"
        raise RouteError(f"no ride found ({reasons})")
    _rank(result)
    return result


def _measure(name, heading_deg, pts, route, kind, limits, target_m, tolerance, attempts) -> Ride:
    cum = route.cumulative_m()
    summ = summarize(cum, [p.ele for p in route.points])
    res = screen(route, limits)
    total = res.total_m or 1.0
    prefer = res.class_m.get(kind.prefer, 0.0) / total if kind.prefer else 0.0
    return Ride(
        direction=name,
        heading_deg=heading_deg,
        waypoints=pts,
        route=route,
        distance_m=cum[-1],
        gain_m=None if summ is None else summ.gain_m,
        shape=route_shape(route),
        screen=res,
        prefer_share=prefer,
        within_tolerance=abs(cum[-1] / target_m - 1.0) <= tolerance,
        attempts=attempts,
    )


SHARE_STEP = 0.05  # surface shares this close count as a tie, so a small difference does not outrank a better shape


def rank_key(ride: Ride, result: SearchResult) -> tuple:
    """Nothing flagged first, then the right length, then not an out-and-back (for loops), then the
    preferred surface, then the least distance ridden twice, then the closest to the target length."""
    wrong_shape = result.shape == "loop" and ride.shape.kind not in ("loop", "lollipop")
    return (
        ride.needs_attention,
        not ride.within_tolerance,
        wrong_shape,
        -math.floor(ride.prefer_share / SHARE_STEP + 1e-9),
        round(ride.shape.retraced_share, 2) if result.shape == "loop" else 0.0,
        abs(ride.distance_m / result.target_m - 1.0),
        ride.heading_deg,
    )


def ranking_note(result: SearchResult) -> str:
    parts = ["nothing flagged first", f"then within {100 * result.tolerance:.0f}% of the target length"]
    if result.shape == "loop":
        parts.append("then loops and lollipops before out-and-backs")
    if result.kind.prefer:
        parts.append(f"then the highest {result.kind.prefer} share (in {100 * SHARE_STEP:.0f}% steps)")
    if result.shape == "loop":
        parts.append("then the least distance ridden twice")
    parts.append("then the closest to the target length")
    return "Ranked by: " + ", ".join(parts) + "."


def _rank(result: SearchResult) -> None:
    result.rides.sort(key=lambda r: rank_key(r, result))
    kept: List[Ride] = []
    for ride in result.rides:
        for other in kept:
            if same_ride(other.route, ride.route):
                ride.duplicate_of = other.rank
                break
        else:
            kept.append(ride)
            ride.rank = len(kept)


def _follows(samples, index: SegmentIndex) -> bool:
    """True when at least DUPLICATE_SHARE of the samples lie within DUPLICATE_THRESHOLD_M of the indexed line.

    The search around each sample stops at the threshold, and the count stops
    as soon as the answer is known, so rides far apart are cheap to tell apart.
    """
    allowed_misses = int((1.0 - DUPLICATE_SHARE) * len(samples))
    misses = 0
    for x, y, _ in samples:
        if index.nearest(x, y, DUPLICATE_THRESHOLD_M) > DUPLICATE_THRESHOLD_M:
            misses += 1
            if misses > allowed_misses:
                return False
    return bool(samples)


def same_ride(a: Route, b: Route) -> bool:
    """True when each route follows the other for at least DUPLICATE_SHARE of its length."""
    proj = LocalProjection.around(a.latlons() + b.latlons())
    line_a = [proj.to_xy(lat, lon) for lat, lon in a.latlons()]
    line_b = [proj.to_xy(lat, lon) for lat, lon in b.latlons()]
    return (
        _follows(sample_line(line_a, DUPLICATE_STEP_M), SegmentIndex(line_b))
        and _follows(sample_line(line_b, DUPLICATE_STEP_M), SegmentIndex(line_a))
    )


def ride_name(result: SearchResult, ride: Ride) -> str:
    miles = ride.distance_m / 1609.344
    return f"{result.kind.name} {result.shape} {ride.rank} ({ride.direction}, {miles:.1f} mi)"


def save_names(top: int) -> List[str]:
    return [f"ride-{k}.gpx" for k in range(1, top + 1)]
