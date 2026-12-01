"""Elevation profile: smoothing, gain and loss, grades and climbs.

Method, in order:

1. Resample the profile every ``RESAMPLE_M`` meters along the route by linear
   interpolation, so dense and sparse parts of a file weigh the same.
2. Smooth with a centered moving average over ``SMOOTH_WINDOW_M`` meters
   (shorter at the ends of the route).
3. Count gain and loss with a ``HYSTERESIS_M`` hysteresis: the profile has to
   reverse by at least that much before a new climb or descent starts, so
   wiggles smaller than the threshold are ignored. Each counted leg runs from
   one turning point to the next, so real climbs are counted in full.

Grades come from the smoothed profile. A sustained climb is a stretch where
the grade over a centered ``CLIMB_WINDOW_M`` window stays at or above
``CLIMB_MIN_GRADE``, allowing easier breaks shorter than ``CLIMB_WINDOW_M``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

RESAMPLE_M = 20.0
SMOOTH_WINDOW_M = 100.0
HYSTERESIS_M = 3.0
CLIMB_WINDOW_M = 200.0
CLIMB_MIN_GRADE = 0.02
CLIMB_MIN_GAIN_M = 10.0
STEEPEST_LENGTH_M = 200.0

# Grade bins in percent: (low, high) with None for open ends.
GRADE_BINS: Tuple[Tuple[Optional[float], Optional[float]], ...] = (
    (None, -10.0),
    (-10.0, -6.0),
    (-6.0, -3.0),
    (-3.0, -1.0),
    (-1.0, 1.0),
    (1.0, 3.0),
    (3.0, 6.0),
    (6.0, 10.0),
    (10.0, None),
)


@dataclass
class Climb:
    start_m: float
    end_m: float
    gain_m: float

    @property
    def length_m(self) -> float:
        return self.end_m - self.start_m

    @property
    def avg_grade(self) -> float:
        return self.gain_m / self.length_m if self.length_m > 0 else 0.0


@dataclass
class ElevationSummary:
    points_with_ele: int
    raw_gain_m: float
    raw_loss_m: float
    gain_m: float
    loss_m: float
    min_m: float
    max_m: float
    histogram: List[dict]
    climbs: List[Climb]
    longest_climb: Optional[Climb]
    steepest_grade: Optional[float]
    steepest_at_m: Optional[float]


def fill_missing(cum: Sequence[float], ele: Sequence[Optional[float]]) -> Optional[List[float]]:
    """Interpolate missing elevations by distance; None if fewer than two known."""
    known = [i for i, e in enumerate(ele) if e is not None]
    if len(known) < 2:
        return None
    out: List[float] = [0.0] * len(ele)
    first, last = known[0], known[-1]
    for i in range(0, first):
        out[i] = float(ele[first])  # type: ignore[arg-type]
    for i in range(last, len(ele)):
        out[i] = float(ele[last])  # type: ignore[arg-type]
    for a, b in zip(known, known[1:]):
        ea, eb = float(ele[a]), float(ele[b])  # type: ignore[arg-type]
        span = cum[b] - cum[a]
        for i in range(a, b):
            t = (cum[i] - cum[a]) / span if span > 0 else 0.0
            out[i] = ea + t * (eb - ea)
    return out


def resample(cum: Sequence[float], values: Sequence[float], step: float = RESAMPLE_M) -> Tuple[List[float], List[float]]:
    """Values at every ``step`` meters from 0 to the end (end included)."""
    total = cum[-1]
    n = int(total // step)
    dists = [i * step for i in range(n + 1)]
    if total - dists[-1] > 1e-9:
        dists.append(total)
    out = []
    j = 0
    for d in dists:
        while j < len(cum) - 2 and cum[j + 1] < d:
            j += 1
        a, b = cum[j], cum[j + 1]
        t = (d - a) / (b - a) if b > a else 0.0
        t = 0.0 if t < 0 else (1.0 if t > 1 else t)
        out.append(values[j] + t * (values[j + 1] - values[j]))
    return dists, out


def moving_average(values: Sequence[float], half_width: int) -> List[float]:
    """Centered moving average with a window of ``2 * half_width + 1`` samples."""
    n = len(values)
    if half_width <= 0 or n == 0:
        return list(values)
    prefix = [0.0]
    for v in values:
        prefix.append(prefix[-1] + v)
    out = []
    for i in range(n):
        lo = max(0, i - half_width)
        hi = min(n, i + half_width + 1)
        out.append((prefix[hi] - prefix[lo]) / (hi - lo))
    return out


def turning_points(values: Sequence[float], threshold: float) -> List[int]:
    """Indices of the turning points of a zig-zag filter with ``threshold``.

    The first index is always 0. A new turning point is confirmed when the
    profile moves back by at least ``threshold`` from the current extreme.
    Until the first move of ``threshold`` the running low and high are
    tracked, so a small dip before the first climb (or a small rise before
    the first descent) becomes a turning point and the climb is counted from
    its true low point.
    """
    n = len(values)
    if n == 0:
        return []
    pivots = [0]
    trend = 0
    ext = 0
    lo = hi = 0  # running low and high while no trend is established
    for i in range(1, n):
        x = values[i]
        if trend == 0:
            if x - values[lo] >= threshold:
                if lo != 0:
                    pivots.append(lo)
                trend, ext = 1, i
            elif values[hi] - x >= threshold:
                if hi != 0:
                    pivots.append(hi)
                trend, ext = -1, i
            else:
                if x < values[lo]:
                    lo = i
                if x > values[hi]:
                    hi = i
        elif trend == 1:
            if x > values[ext]:
                ext = i
            elif values[ext] - x >= threshold:
                pivots.append(ext)
                trend, ext = -1, i
        else:
            if x < values[ext]:
                ext = i
            elif x - values[ext] >= threshold:
                pivots.append(ext)
                trend, ext = 1, i
    if trend != 0 and ext != pivots[-1]:
        pivots.append(ext)
    return pivots


def gain_loss(values: Sequence[float], threshold: float = HYSTERESIS_M) -> Tuple[float, float]:
    """Total gain and loss with hysteresis ``threshold`` (same units as values)."""
    pivots = turning_points(values, threshold)
    gain = loss = 0.0
    for a, b in zip(pivots, pivots[1:]):
        d = values[b] - values[a]
        if d > 0:
            gain += d
        else:
            loss -= d
    return gain, loss


def raw_gain_loss(values: Sequence[float]) -> Tuple[float, float]:
    """Point-to-point sum of rises and drops, with no smoothing."""
    gain = loss = 0.0
    for a, b in zip(values, values[1:]):
        if b > a:
            gain += b - a
        else:
            loss += a - b
    return gain, loss


def grade_histogram(dists: Sequence[float], values: Sequence[float]) -> List[dict]:
    """Distance in each grade bin, from consecutive samples of a profile."""
    totals = [0.0] * len(GRADE_BINS)
    for i in range(len(dists) - 1):
        run = dists[i + 1] - dists[i]
        if run <= 0:
            continue
        grade = 100.0 * (values[i + 1] - values[i]) / run
        for k, (lo, hi) in enumerate(GRADE_BINS):
            if (lo is None or grade >= lo) and (hi is None or grade < hi):
                totals[k] += run
                break
    whole = sum(totals)
    return [
        {"low_pct": lo, "high_pct": hi, "distance_m": t, "share": (t / whole if whole else 0.0)}
        for (lo, hi), t in zip(GRADE_BINS, totals)
    ]


def sustained_climbs(
    dists: Sequence[float],
    values: Sequence[float],
    window_m: float = CLIMB_WINDOW_M,
    min_grade: float = CLIMB_MIN_GRADE,
    min_gain_m: float = CLIMB_MIN_GAIN_M,
) -> List[Climb]:
    """Climbs on an evenly resampled, smoothed profile (see module docstring)."""
    n = len(dists)
    if n < 3:
        return []
    step = dists[1] - dists[0]
    k = max(1, int(round(window_m / 2 / step)))
    climbing = []
    for i in range(n):
        lo, hi = max(0, i - k), min(n - 1, i + k)
        run = dists[hi] - dists[lo]
        climbing.append(run > 0 and (values[hi] - values[lo]) / run >= min_grade)

    runs: List[List[int]] = []
    i = 0
    while i < n:
        if climbing[i]:
            j = i
            while j + 1 < n and climbing[j + 1]:
                j += 1
            if runs and dists[i] - dists[runs[-1][1]] < window_m:
                runs[-1][1] = j
            else:
                runs.append([i, j])
            i = j + 1
        else:
            i += 1

    climbs = []
    for s, t in runs:
        # The window marks up to half a window of flat ground on each side;
        # trim to the low point near the start and the high point near the end.
        head = range(s, min(t, s + 2 * k) + 1)
        tail = range(max(s, t - 2 * k), t + 1)
        a = min(head, key=lambda q: (values[q], q))
        b = max(tail, key=lambda q: (values[q], -q))
        if b <= a:
            continue
        gain = values[b] - values[a]
        length = dists[b] - dists[a]
        if gain >= min_gain_m and length > 0 and gain / length >= min_grade:
            climbs.append(Climb(dists[a], dists[b], gain))
    return climbs


def steepest(dists: Sequence[float], values: Sequence[float], length_m: float = STEEPEST_LENGTH_M) -> Tuple[Optional[float], Optional[float]]:
    """Steepest average grade over ``length_m`` and where it starts."""
    if len(dists) < 2 or dists[-1] < length_m:
        return None, None
    step = dists[1] - dists[0]
    k = max(1, int(round(length_m / step)))
    best, at = None, None
    for i in range(len(dists) - k):
        run = dists[i + k] - dists[i]
        g = (values[i + k] - values[i]) / run
        if best is None or g > best:
            best, at = g, dists[i]
    return best, at


def smoothed_profile(cum: Sequence[float], ele: Sequence[Optional[float]]) -> Optional[Tuple[List[float], List[float]]]:
    """Resampled and smoothed profile, or None without elevation data."""
    filled = fill_missing(cum, ele)
    if filled is None or cum[-1] <= 0:
        return None
    dists, values = resample(cum, filled, RESAMPLE_M)
    half = int(round(SMOOTH_WINDOW_M / 2 / RESAMPLE_M))
    return dists, moving_average(values, half)


def summarize(cum: Sequence[float], ele: Sequence[Optional[float]]) -> Optional[ElevationSummary]:
    """Full elevation summary of a route, or None without elevation data."""
    prof = smoothed_profile(cum, ele)
    if prof is None:
        return None
    dists, values = prof
    known = [e for e in ele if e is not None]
    raw_gain, raw_loss = raw_gain_loss(known)
    gain, loss = gain_loss(values, HYSTERESIS_M)
    climbs = sustained_climbs(dists, values)
    longest = max(climbs, key=lambda c: (c.length_m, c.gain_m)) if climbs else None
    grade, at = steepest(dists, values)
    return ElevationSummary(
        points_with_ele=len(known),
        raw_gain_m=raw_gain,
        raw_loss_m=raw_loss,
        gain_m=gain,
        loss_m=loss,
        min_m=min(values),
        max_m=max(values),
        histogram=grade_histogram(dists, values),
        climbs=climbs,
        longest_climb=longest,
        steepest_grade=grade,
        steepest_at_m=at,
    )
