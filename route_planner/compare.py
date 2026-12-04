"""Route integrity (planned versus routed) and route shape checks.

A routing engine asked to rebuild a planned route from a few waypoints can
quietly take a different way round a rough, private or closed section. The
comparison samples each route every few meters and finds the distance from
every sample to the other route's line. Stretches farther away than the
threshold are reported, together with the length difference.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from .geo import LocalProjection, RouteError, haversine_m, point_segment_m
from .gpx import MAX_ROUTE_M, Route, check_extent

SAMPLE_M = 10.0
DEFAULT_THRESHOLD_M = 50.0
DEFAULT_MIN_STRETCH_M = 100.0
DEFAULT_LENGTH_TOLERANCE = 0.05
SEARCH_CAP_M = 2000.0

LOOP_GAP_M = 200.0
LOOP_GAP_SHARE = 0.2  # the start-to-end gap must also be at most this share of the length
RETRACE_RADIUS_M = 30.0
RETRACE_MIN_SEPARATION_M = 300.0
SHAPE_SAMPLE_M = 25.0
# Nearby samples checked for each sample, over all nine cells around it. A
# route passes one spot only a few times, so this changes nothing for a ride,
# but it stops many laps of a tiny circuit from costing (samples nearby) squared.
RETRACE_SAMPLE_CAP = 128
# Samples whose retracing is checked. Past this (500 km at 25 m), every k-th
# sample is checked and the share is estimated from those, so the work stays
# bounded however long the route is.
MAX_SHAPE_CHECKS = 20_000


def _project(routes: Sequence[Route]) -> LocalProjection:
    pts = [(p.lat, p.lon) for r in routes for p in r.points]
    return LocalProjection.around(pts)


def _xy_line(route: Route, proj: LocalProjection) -> List[Tuple[float, float]]:
    return [proj.to_xy(p.lat, p.lon) for p in route.points]


def _cum_xy(line: Sequence[Tuple[float, float]]) -> List[float]:
    out = [0.0]
    for (x1, y1), (x2, y2) in zip(line, line[1:]):
        out.append(out[-1] + math.hypot(x2 - x1, y2 - y1))
    return out


def sample_line(line: Sequence[Tuple[float, float]], step: float) -> List[Tuple[float, float, float]]:
    """Points every ``step`` meters along a projected line, as (x, y, distance).

    The route's length limit is checked on great-circle distance, but the
    projected line can be far longer (near a pole a short hop spans many
    projected kilometers), so the number of samples is capped here too.
    """
    cum = _cum_xy(line)
    total = cum[-1]
    if total > 2 * MAX_ROUTE_M:
        raise RouteError(
            f"the route spans {total / 1000:,.0f} km on the flat map this tool measures on, more than "
            f"twice its {MAX_ROUTE_M / 1000:,.0f} km limit; a route that close to a pole is not supported"
        )
    out = []
    j = 0
    d = 0.0
    while True:
        while j < len(line) - 2 and cum[j + 1] < d:
            j += 1
        a, b = cum[j], cum[j + 1]
        t = (d - a) / (b - a) if b > a else 0.0
        t = min(1.0, max(0.0, t))
        (x1, y1), (x2, y2) = line[j], line[j + 1]
        out.append((x1 + t * (x2 - x1), y1 + t * (y2 - y1), d))
        if d >= total:
            break
        d = min(total, d + step)
    return out


class SegmentIndex:
    """Grid index over the segments of a projected line for nearest-distance queries.

    Each segment is registered only in the cells it passes through, so the
    index grows with the length of the line, not with the area of each
    segment's bounding box (a single long diagonal segment would otherwise
    fill a square of cells).
    """

    def __init__(self, line: Sequence[Tuple[float, float]], cell: float = 100.0) -> None:
        self.line = list(line)
        self.cell = cell
        self.buckets: Dict[Tuple[int, int], List[int]] = defaultdict(list)
        for i in range(len(self.line) - 1):
            for key in self._cells_along(self.line[i], self.line[i + 1]):
                self.buckets[key].append(i)

    def _cells_along(self, a: Tuple[float, float], b: Tuple[float, float]) -> set:
        """Every grid cell the segment AB touches (a small superset, never a subset).

        The segment is cut into pieces no longer than half a cell; a piece
        that short spans at most two cells in each direction, so the cells of
        its bounding box cover it with room to spare at cell edges.
        """
        (x1, y1), (x2, y2) = a, b
        pieces = max(1, int(math.ceil(math.hypot(x2 - x1, y2 - y1) / (self.cell / 2))))
        cells = set()
        px, py = x1, y1
        for k in range(1, pieces + 1):
            t = k / pieces
            qx, qy = (x2, y2) if k == pieces else (x1 + t * (x2 - x1), y1 + t * (y2 - y1))
            for cx in range(self._c(min(px, qx)), self._c(max(px, qx)) + 1):
                for cy in range(self._c(min(py, qy)), self._c(max(py, qy)) + 1):
                    cells.add((cx, cy))
            px, py = qx, qy
        return cells

    def _c(self, v: float) -> int:
        return int(math.floor(v / self.cell))

    def reach(self, cap: float = SEARCH_CAP_M) -> float:
        """Distances up to this are found exactly; ``nearest`` gives ``math.inf`` beyond it.

        It is a little more than ``cap``: the search covers whole rings of cells.
        """
        return (int(math.ceil(cap / self.cell)) + 1) * self.cell

    def nearest(self, x: float, y: float, cap: float = SEARCH_CAP_M) -> float:
        """Distance to the line, or ``math.inf`` if it is farther than about ``cap``."""
        return self.nearest_with_bound(x, y, cap, extend=False)[0]

    def nearest_with_bound(
        self, x: float, y: float, cap: float = SEARCH_CAP_M, extend: bool = True
    ) -> Tuple[float, float]:
        """``(distance, lower bound)``: the distance as ``nearest`` gives it,
        and a distance the line is known to be at least that far away.

        Rings of cells are searched outwards. After ring ``r`` every unseen
        segment is at least ``r * cell`` away, so the search can stop once the
        best distance found is no more than that. A line beyond ``reach`` is
        reported as ``math.inf``. In that case, with ``extend``, the search
        goes on to twice as many rings, only to prove a larger lower bound, so
        that ``off_track`` can pass the next samples without searching at all.
        """
        cx, cy = self._c(x), self._c(y)
        best = math.inf
        seen = set()
        max_ring = int(math.ceil(cap / self.cell)) + 1
        far_ring = 2 * max_ring if extend else max_ring
        for r in range(far_ring + 1):
            for gx, gy in _ring(cx, cy, r):
                for i in self.buckets.get((gx, gy), ()):
                    if i in seen:
                        continue
                    seen.add(i)
                    (x1, y1), (x2, y2) = self.line[i], self.line[i + 1]
                    d = point_segment_m(x, y, x1, y1, x2, y2)
                    if d < best:
                        best = d
            if best <= r * self.cell:
                return (best if r <= max_ring else math.inf), best
        return math.inf, far_ring * self.cell


def _ring(cx: int, cy: int, r: int):
    if r == 0:
        yield (cx, cy)
        return
    for gx in range(cx - r, cx + r + 1):
        yield (gx, cy - r)
        yield (gx, cy + r)
    for gy in range(cy - r + 1, cy + r):
        yield (cx - r, gy)
        yield (cx + r, gy)


@dataclass
class OffStretch:
    start_m: float
    end_m: float
    max_away_m: float  # math.inf if beyond the search cap

    @property
    def length_m(self) -> float:
        return self.end_m - self.start_m


def off_track(
    samples: Sequence[Tuple[float, float, float]],
    other: SegmentIndex,
    threshold: float,
    min_stretch: float,
    step: float,
) -> Tuple[List[OffStretch], float, float]:
    """Stretches of ``samples`` farther than ``threshold`` from ``other``.

    Returns the stretches, the share of samples within the threshold and the
    largest distance seen (``math.inf`` if beyond the search cap).

    A sample ``m`` meters (along the samples) from the last searched one is
    at least ``bound - m`` from the other route. While that stays above the
    index's reach, the sample is beyond the reach without a search, and the
    distances are exactly those that searching every sample would give. This
    keeps routes that run far apart for a long way from costing a full search
    at every sample.
    """
    stretches: List[OffStretch] = []
    within = 0
    worst = 0.0
    run_start: Optional[int] = None
    run_max = 0.0
    dists = []
    reach = other.reach(SEARCH_CAP_M)
    bound = 0.0
    prev: Optional[Tuple[float, float]] = None
    for x, y, _ in samples:
        if prev is not None:
            bound -= math.hypot(x - prev[0], y - prev[1])
        if bound > reach:
            d = math.inf
        else:
            d, bound = other.nearest_with_bound(x, y, SEARCH_CAP_M)
        dists.append(d)
        prev = (x, y)
    total_len = samples[-1][2] if samples else 0.0
    for i, d in enumerate(dists + [0.0]):
        off = i < len(dists) and d > threshold
        if i < len(dists):
            if not off:
                within += 1
            worst = max(worst, d)
        if off:
            if run_start is None:
                run_start, run_max = i, d
            else:
                run_max = max(run_max, d)
        elif run_start is not None:
            first = samples[run_start][2]
            last = samples[i - 1][2]
            # Each off sample stands for half a step on either side.
            start = max(0.0, first - step / 2)
            end = min(total_len, last + step / 2)
            if end - start >= min_stretch:
                stretches.append(OffStretch(start, end, run_max))
            run_start = None
    share = within / len(dists) if dists else 1.0
    return stretches, share, worst


@dataclass
class Comparison:
    planned_m: float
    routed_m: float
    threshold_m: float
    planned_within_share: float
    routed_within_share: float
    skipped: List[OffStretch]  # parts of the plan the routed version leaves out
    added: List[OffStretch]  # parts of the routed version that are not in the plan
    max_away_m: float
    length_tolerance: float

    @property
    def length_diff_m(self) -> float:
        return self.routed_m - self.planned_m

    @property
    def length_diff_share(self) -> float:
        return self.length_diff_m / self.planned_m if self.planned_m else 0.0

    @property
    def ok(self) -> bool:
        return not self.skipped and not self.added and abs(self.length_diff_share) <= self.length_tolerance


def compare_routes(
    planned: Route,
    routed: Route,
    threshold_m: float = DEFAULT_THRESHOLD_M,
    min_stretch_m: float = DEFAULT_MIN_STRETCH_M,
    length_tolerance: float = DEFAULT_LENGTH_TOLERANCE,
) -> Comparison:
    if threshold_m <= 0 or min_stretch_m < 0 or length_tolerance < 0:
        raise RouteError("the threshold must be positive; the minimum stretch and tolerance must not be negative")
    # load_route already checks this; routes built in code are checked here too.
    check_extent(planned, planned.source or "planned route")
    check_extent(routed, routed.source or "routed route")
    proj = _project([planned, routed])
    line_a = _xy_line(planned, proj)
    line_b = _xy_line(routed, proj)
    # Sampling first also checks the projected length before the index covers it.
    samples_a = sample_line(line_a, SAMPLE_M)
    samples_b = sample_line(line_b, SAMPLE_M)
    cell = max(100.0, threshold_m)
    idx_a = SegmentIndex(line_a, cell)
    idx_b = SegmentIndex(line_b, cell)
    skipped, share_a, worst_a = off_track(samples_a, idx_b, threshold_m, min_stretch_m, SAMPLE_M)
    added, share_b, worst_b = off_track(samples_b, idx_a, threshold_m, min_stretch_m, SAMPLE_M)
    return Comparison(
        planned_m=planned.length_m(),
        routed_m=routed.length_m(),
        threshold_m=threshold_m,
        planned_within_share=share_a,
        routed_within_share=share_b,
        skipped=skipped,
        added=added,
        max_away_m=max(worst_a, worst_b),
        length_tolerance=length_tolerance,
    )


@dataclass
class Shape:
    kind: str
    start_end_gap_m: float
    retraced_share: float


def route_shape(route: Route) -> Shape:
    """Classify a route as loop, out-and-back, lollipop or point-to-point.

    A sample counts as retraced when another part of the route, at least
    ``RETRACE_MIN_SEPARATION_M`` away along the route, passes within
    ``RETRACE_RADIUS_M`` in the opposite direction. A route is closed when its
    start and end are within ``LOOP_GAP_M`` of each other and within
    ``LOOP_GAP_SHARE`` of its length.
    """
    first, last = route.points[0], route.points[-1]
    gap = haversine_m(first.lat, first.lon, last.lat, last.lon)
    proj = _project([route])
    samples = sample_line(_xy_line(route, proj), SHAPE_SAMPLE_M)
    n = len(samples)
    headings = []
    for i in range(n):
        a = samples[max(0, i - 1)]
        b = samples[min(n - 1, i + 1)]
        headings.append(math.atan2(b[1] - a[1], b[0] - a[0]))
    cell = RETRACE_RADIUS_M
    grid: Dict[Tuple[int, int], List[int]] = defaultdict(list)
    for i, (x, y, _) in enumerate(samples):
        grid[(int(math.floor(x / cell)), int(math.floor(y / cell)))].append(i)
    retraced = 0
    r2 = RETRACE_RADIUS_M * RETRACE_RADIUS_M
    stride = max(1, math.ceil(n / MAX_SHAPE_CHECKS))
    checked = range(0, n, stride)
    for i in checked:
        x, y, d = samples[i]
        cx, cy = int(math.floor(x / cell)), int(math.floor(y / cell))
        hit = False
        # Samples within the separation are at most a few dozen (they are
        # SHAPE_SAMPLE_M apart along the route) and skipped cheaply; the others
        # examined are capped.
        examined = 0
        for gx in (cx - 1, cx, cx + 1):
            for gy in (cy - 1, cy, cy + 1):
                for j in grid.get((gx, gy), ()):
                    xj, yj, dj = samples[j]
                    if abs(dj - d) < RETRACE_MIN_SEPARATION_M:
                        continue
                    examined += 1
                    if examined > RETRACE_SAMPLE_CAP:
                        break
                    if (xj - x) ** 2 + (yj - y) ** 2 > r2:
                        continue
                    turn = abs((headings[i] - headings[j] + math.pi) % (2 * math.pi) - math.pi)
                    if turn > math.radians(120):
                        hit = True
                        break
                if hit or examined > RETRACE_SAMPLE_CAP:
                    break
            if hit or examined > RETRACE_SAMPLE_CAP:
                break
        if hit:
            retraced += 1
    share = retraced / len(checked) if n else 0.0
    # A short or straight route also has its ends close together, so the gap
    # must be small next to the route's length too.
    length = samples[-1][2] if samples else 0.0
    closed = gap <= min(LOOP_GAP_M, LOOP_GAP_SHARE * length)
    if share >= 0.75:
        kind = "out-and-back"
    elif closed and share <= 0.15:
        kind = "loop"
    elif closed:
        kind = "lollipop"
    else:
        kind = "point-to-point"
    return Shape(kind, gap, share)
