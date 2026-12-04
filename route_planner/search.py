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

This is the only module that uses the network. Each request holds the
waypoints and the profile name and identifies the tool by name and version.
It goes straight to the one server given: proxy settings are ignored and
redirects are refused. The server's answer is treated as untrusted input:
its size, point count, length, tags and the time it may take are all capped.
"""

from __future__ import annotations

import http.client
import math
import re
import socket
import statistics
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from . import __version__
from .compare import SegmentIndex, Shape, route_shape, sample_line
from .elevation import summarize
from .geo import LocalProjection, RouteError, haversine_m, point_segment_m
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
MAX_PAUSE_S = 60.0
SAME_FAILURES_STOP = 3  # this many directions in a row failing the same way end the search
SEARCH_DEADLINE_S = 600.0  # no new request starts after this long; the rides found so far are kept
MIN_TARGET_M = 3_000.0
MAX_TARGET_M = 300_000.0

# Limits on what a server may send back. An honest answer is far inside all of them.
TIMEOUT_S = 60.0  # for any one read from the server
DEADLINE_S = 120.0  # for a whole request, however the answer is paced
MAX_ANSWER_BYTES = 5 * 1024 * 1024
MAX_ANSWER_POINTS = 50_000
MAX_LENGTH_RATIO = 4.0  # an answer longer than this many times the target is refused
NEAR_START_M = 5_000.0  # an answer must start and end this close to the start point
MAX_TAGS_PER_STRETCH = 64
MAX_ANSWER_TAGS = 50_000  # way tags in one answer, counting each message row once (a real 50 km ride has about 100)
MAX_TAG_CHARS = 255  # OpenStreetMap's own limit for a key or a value
MAX_REASON_CHARS = 200  # of a server's message kept in a note or an error

DUPLICATE_THRESHOLD_M = 50.0
DUPLICATE_SHARE = 0.8  # two rides that share this much of their length both ways are the same ride
DUPLICATE_STEP_M = 25.0  # sample spacing for that check
DUPLICATE_WORK = 10_000_000  # point-to-segment distances the check may compute in one search
USER_AGENT = f"gravel-route-planner/{__version__}"

Fetch = Callable[[str], bytes]


class NetworkError(RouteError):
    """The server cannot be reached, is turning requests away or redirects them; the search stops."""


class AnswerError(RouteError):
    """The server answered, but not with a usable route; that direction is skipped."""


def clip(text: str, limit: int = MAX_REASON_CHARS) -> str:
    return text if len(text) <= limit else text[:limit] + "..."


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

_REDIRECTED = (
    "the server redirected the request (HTTP {code}); give the address it redirects to "
    "with --server-base if you trust it"
)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects, so requests only ever go to the server that was given."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102 (urllib's signature)
        raise NetworkError(_REDIRECTED.format(code=code))


def _snippet(data: bytes, limit: int = MAX_REASON_CHARS) -> str:
    return clip(" ".join(data[: 4 * limit].decode("utf-8", "replace").split()), limit)


def _get(url: str, host: str, timeout: float, limit: int) -> bytes:
    # An empty ProxyHandler turns off proxies from the environment and the system
    # settings: the request goes to the server that was given, or nowhere.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/geo+json, application/json"})
    try:
        with opener.open(request, timeout=timeout) as answer:
            data = answer.read(limit + 1)
    except urllib.error.HTTPError as exc:
        if 300 <= exc.code < 400:  # a redirect urllib did not hand to _NoRedirect (308 before Python 3.11, or to another scheme)
            raise NetworkError(_REDIRECTED.format(code=exc.code)) from None
        if exc.code in (429, 503):
            raise NetworkError(f"the server is busy or limiting requests (HTTP {exc.code}); try again later") from None
        try:
            body = exc.read(4096)
        except (OSError, http.client.HTTPException):
            body = b""
        detail = _snippet(body) or _snippet(str(exc.reason).encode("utf-8", "replace"))
        raise AnswerError(f"the server answered HTTP {exc.code}: {detail}") from None
    except urllib.error.URLError as exc:
        raise NetworkError(f"cannot reach {host}: {clip(str(exc.reason))}") from None
    except (socket.timeout, TimeoutError):
        raise NetworkError(f"{host} did not answer within {timeout:g} seconds") from None
    except (OSError, http.client.HTTPException, ValueError) as exc:
        raise NetworkError(f"cannot reach {host}: {clip(str(exc))}") from None
    if len(data) > limit:
        raise AnswerError(f"the answer is larger than {limit / (1024 * 1024):g} MB")
    return data


def http_fetch(url: str, timeout: float = TIMEOUT_S, limit: int = MAX_ANSWER_BYTES, deadline: float = DEADLINE_S) -> bytes:
    """GET ``url`` (http or https only) and return at most ``limit`` bytes of the answer.

    ``timeout`` bounds each read and ``deadline`` the whole request: the
    request runs in a helper thread, so a server that sends its answer a byte
    at a time, or never finishes its headers, cannot hold the search.
    """
    try:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname
    except ValueError as exc:
        raise NetworkError(f"invalid server address ({exc})") from None
    if parts.scheme not in ("http", "https") or not host:
        raise NetworkError(f"only http and https server addresses are supported, not {clip(repr(url))}")
    box: Dict[str, object] = {}

    def work() -> None:
        try:
            box["data"] = _get(url, host, timeout, limit)
        except BaseException as exc:  # handed to the caller below
            box["error"] = exc

    worker = threading.Thread(target=work, name="route-planner-fetch", daemon=True)
    worker.start()
    worker.join(deadline)
    if worker.is_alive():
        raise NetworkError(f"{host} took longer than {deadline:g} seconds to answer")
    if "error" in box:
        raise box["error"]  # type: ignore[misc]
    return box["data"]  # type: ignore[return-value]


# --- checking an answer -------------------------------------------------------

_TAG_KEY = re.compile(r"[A-Za-z0-9_:.\-]{1,%d}" % MAX_TAG_CHARS)
# Control, format, surrogate and private-use characters, and line and paragraph
# separators. Unassigned code points are kept: which ones are unassigned depends
# on the Python version, and the cleaning should not.
_UNSEEN = {"Cc", "Cf", "Cs", "Co", "Zl", "Zp"}


def _clean_tags(tags: Dict[str, str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for key, value in tags.items():
        if len(out) >= MAX_TAGS_PER_STRETCH:
            break
        if not isinstance(key, str) or not isinstance(value, str) or not _TAG_KEY.fullmatch(key):
            continue
        kept = "".join(c for c in value[: 4 * MAX_TAG_CHARS] if unicodedata.category(c) not in _UNSEEN)
        kept = " ".join(kept.split())[:MAX_TAG_CHARS].rstrip()
        if kept:
            out[key] = kept
    return out


def clean_tags(route: Route) -> None:
    """Reduce the answer's way tags to what a map can hold, in place.

    Keys must look like OpenStreetMap keys, values lose invisible characters
    and anything past OpenStreetMap's 255-character limit, and a stretch keeps
    at most MAX_TAGS_PER_STRETCH tags. The screen, the listing and a saved GPX
    file then all see the same tags.
    """
    done: Dict[int, Optional[Dict[str, str]]] = {}
    same: Dict[tuple, Dict[str, str]] = {}  # rows with the same tags share one dict
    for i, tags in enumerate(route.seg_tags):
        if not tags:
            continue
        key = id(tags)
        if key not in done:
            cleaned = _clean_tags(tags)
            done[key] = same.setdefault(tuple(cleaned.items()), cleaned) if cleaned else None
        route.seg_tags[i] = done[key]


def check_answer(route: Route, start: Tuple[float, float], target_m: float) -> None:
    """Refuse an answer that is not plausibly the ride that was asked for."""
    if len(route.points) > MAX_ANSWER_POINTS:
        raise AnswerError(
            f"the answer has {len(route.points):,} points, more than the {MAX_ANSWER_POINTS:,} this tool accepts"
        )
    for end in (route.points[0], route.points[-1]):
        if haversine_m(start[0], start[1], end.lat, end.lon) > NEAR_START_M:
            raise AnswerError(f"the answer does not start and end within {NEAR_START_M / 1000:g} km of the start")
    ratio = route.length_m() / target_m
    if ratio > MAX_LENGTH_RATIO:
        raise AnswerError(f"the answer is {ratio:.0f} times the target length")
    rows = {id(t): len(t) for t in route.seg_tags if t}
    if sum(rows.values()) > MAX_ANSWER_TAGS:
        raise AnswerError(
            f"the answer carries {sum(rows.values()):,} way tags, more than the {MAX_ANSWER_TAGS:,} this tool accepts"
        )
    clean_tags(route)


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
    stopped: Optional[str] = None  # why the search stopped early, if it did
    repeats_unchecked: bool = False  # the check for repeated rides ran out of its work budget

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
            f"the ride length must be {MIN_TARGET_M / 1000:g} to {MAX_TARGET_M / 1000:g} km "
            f"({MIN_TARGET_M / 1609.344:.1f} to {MAX_TARGET_M / 1609.344:.0f} miles)"
        )


def check_settings(start, target_m, shape, directions, profile, server, max_requests, tolerance, pause_s) -> None:
    """Refuse settings the search cannot use, before any request is sent."""
    check_target(target_m)
    if shape not in SHAPES:
        raise RouteError(f"shape must be one of {', '.join(SHAPES)}")
    headings(directions)
    if not 1 <= max_requests <= MAX_REQUESTS:
        raise RouteError(f"the request limit must be 1 to {MAX_REQUESTS}")
    if not (math.isfinite(tolerance) and 0 < tolerance < 1):
        raise RouteError("the distance tolerance must be between 0 and 100%")
    if not (math.isfinite(pause_s) and 0 <= pause_s <= MAX_PAUSE_S):
        raise RouteError(f"the pause between requests must be 0 to {MAX_PAUSE_S:g} seconds")
    brouter_api_url([start, start], profile, server)  # checks the start, the profile name and the server address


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
    clock: Optional[Callable[[], float]] = None,
) -> SearchResult:
    """Ask the server for one ride per direction, then measure, screen and rank them.

    ``fetch``, ``sleep`` and ``clock`` default to ``http_fetch``, ``time.sleep``
    and ``time.monotonic``; the tests pass stand-ins.
    """
    fetch = fetch or http_fetch
    sleep = sleep or time.sleep
    clock = clock or time.monotonic
    began = clock()
    profile = kind.profile if profile is None else profile
    check_settings(start, target_m, shape, directions, profile, server, max_requests, tolerance, pause_s)
    limits = limits or Limits()
    limits.validate()
    result = SearchResult(start, target_m, kind, shape, profile, server, directions, tolerance)
    factors: List[float] = []
    todo = headings(directions)

    def ask(pts) -> Route:
        url = brouter_api_url(pts, profile, server)  # refuses a waypoint off the map before anything is sent
        if result.requests and clock() - began >= SEARCH_DEADLINE_S:
            raise NetworkError(f"the search reached its {SEARCH_DEADLINE_S / 60:g}-minute limit")
        if result.requests:
            sleep(pause_s)
        result.requests += 1
        data = fetch(url)
        if len(data) > MAX_ANSWER_BYTES:
            raise AnswerError(f"the answer is larger than {MAX_ANSWER_BYTES / (1024 * 1024):g} MB")
        if not data.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"{"):
            raise AnswerError(f"the server did not send GeoJSON: {_snippet(data)}")
        route = route_from_bytes(data, "the server's answer")
        check_answer(route, start, target_m)
        return route

    def keep(name, h, best, attempts) -> None:
        result.rides.append(_measure(name, h, best[1], best[2], kind, limits, target_m, tolerance, attempts))

    last_reason, same = None, 0
    for i, h in enumerate(todo):
        name = compass(h)
        rest = [compass(x) for x in todo[i + 1 :]]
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
                can_retry = attempts == 1 and result.requests + len(rest) < max_requests
                if miss <= tolerance or not can_retry or not MIN_FACTOR <= observed <= MAX_FACTOR:
                    break
                factor = observed
        except NetworkError as exc:
            if not result.rides and best is None:
                raise
            # The server stopped answering part-way: keep the rides found so far and say so.
            result.stopped = clip(str(exc))
            if best is None:
                result.not_tried.append(name)
            else:
                keep(name, h, best, attempts)
            result.not_tried.extend(rest)
            break
        except RouteError as exc:
            if best is None:
                reason = clip(str(exc))
                result.failed.append(Skipped(name, reason))
                same = same + 1 if reason == last_reason else 1
                last_reason = reason
                if same >= SAME_FAILURES_STOP:
                    # Asking again would only repeat the same failure (a profile the server lacks, say).
                    result.stopped = f"{same} directions in a row failed the same way"
                    result.not_tried.extend(rest)
                    break
                continue
        assert best is not None
        last_reason, same = None, 0
        keep(name, h, best, attempts)

    if not result.rides:
        reasons: List[str] = []
        for skipped in result.failed:
            if skipped.reason not in reasons:
                reasons.append(skipped.reason)
        detail = "; ".join(reasons[:3]) or "no direction was tried"
        raise RouteError(f"no ride found ({detail})")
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
    """The order of the listing; ``ranking_note`` says the same in words."""
    wrong_shape = result.shape == "loop" and ride.shape.kind not in ("loop", "lollipop")
    return (
        ride.needs_attention,
        not ride.within_tolerance,
        wrong_shape,
        -math.floor(ride.prefer_share / SHARE_STEP + 1e-9) if result.kind.prefer else 0,
        round(ride.shape.retraced_share, 2) if result.shape == "loop" else 0.0,
        abs(ride.distance_m / result.target_m - 1.0),
        ride.heading_deg,
    )


def ranking_note(result: SearchResult) -> str:
    parts = [
        "rides with nothing flagged and way tags on most of the distance first",
        f"then within {100 * result.tolerance:.0f}% of the target length",
    ]
    if result.shape == "loop":
        parts.append("then loops and lollipops before other shapes")
    if result.kind.prefer:
        parts.append(f"then the highest {result.kind.prefer} share (in {100 * SHARE_STEP:.0f}% steps)")
    if result.shape == "loop":
        parts.append("then the least distance ridden twice (in 1% steps)")
    parts.append("then the closest to the target length")
    return "Ranked by: " + ", ".join(parts) + ". Ties go clockwise from north."


# --- repeats --------------------------------------------------------------------


class _Work:
    """A budget of distance computations shared by every comparison in one search."""

    def __init__(self, budget: int) -> None:
        self.left = budget


def _geometry(route: Route, proj: LocalProjection):
    """(samples every DUPLICATE_STEP_M, segment index) of a route, or None if it cannot be sampled."""
    line = [proj.to_xy(lat, lon) for lat, lon in route.latlons()]
    try:
        return sample_line(line, DUPLICATE_STEP_M), SegmentIndex(line)
    except RouteError:
        return None


def _near(x: float, y: float, index: SegmentIndex, work: _Work) -> bool:
    """True when the indexed line passes within DUPLICATE_THRESHOLD_M of (x, y).

    The threshold is no more than a cell, so only the point's cell and its
    eight neighbors can hold a segment that close.
    """
    cx, cy = int(math.floor(x / index.cell)), int(math.floor(y / index.cell))
    line = index.line
    for gx in (cx - 1, cx, cx + 1):
        for gy in (cy - 1, cy, cy + 1):
            for i in index.buckets.get((gx, gy), ()):
                work.left -= 1
                (x1, y1), (x2, y2) = line[i], line[i + 1]
                if point_segment_m(x, y, x1, y1, x2, y2) <= DUPLICATE_THRESHOLD_M:
                    return True
                if work.left <= 0:
                    return False
    return False


def _follows(samples, index: SegmentIndex, work: _Work) -> bool:
    """True when at least DUPLICATE_SHARE of the samples lie within DUPLICATE_THRESHOLD_M of the indexed line.

    The count stops as soon as the answer is known, so rides far apart are
    cheap to tell apart, and it gives up (not a repeat) when the work budget
    runs out.
    """
    if not samples:
        return False
    allowed_misses = len(samples) - math.ceil(DUPLICATE_SHARE * len(samples) - 1e-9)
    misses = 0
    for x, y, _ in samples:
        if not _near(x, y, index, work):
            misses += 1
            if misses > allowed_misses:
                return False
        if work.left <= 0:
            return False
    return True


def _same(a, b, work: _Work) -> bool:
    return a is not None and b is not None and _follows(a[0], b[1], work) and _follows(b[0], a[1], work)


def same_ride(a: Route, b: Route, work: Optional[_Work] = None) -> bool:
    """True when each route follows the other for at least DUPLICATE_SHARE of its length."""
    proj = LocalProjection.around(a.latlons() + b.latlons())
    return _same(_geometry(a, proj), _geometry(b, proj), work or _Work(DUPLICATE_WORK))


def _rank(result: SearchResult) -> None:
    result.rides.sort(key=lambda r: rank_key(r, result))
    proj = LocalProjection(*result.start)
    work = _Work(DUPLICATE_WORK)
    shapes = [_geometry(ride.route, proj) for ride in result.rides]
    kept: List[int] = []
    for i, ride in enumerate(result.rides):
        for k in kept:
            if _same(shapes[k], shapes[i], work):
                ride.duplicate_of = result.rides[k].rank
                break
        else:
            kept.append(i)
            ride.rank = len(kept)
    result.repeats_unchecked = work.left <= 0


def ride_name(result: SearchResult, ride: Ride) -> str:
    miles = ride.distance_m / 1609.344
    return f"{result.kind.name} {result.shape} {ride.rank} ({ride.direction}, {miles:.1f} mi)"


def save_names(top: int) -> List[str]:
    return [f"ride-{k}.gpx" for k in range(1, top + 1)]
