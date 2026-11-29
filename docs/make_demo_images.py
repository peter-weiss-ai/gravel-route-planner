#!/usr/bin/env python3
"""Draw the demo charts in docs/images/ from the synthetic example files.

    python3 docs/make_demo_images.py           write the SVG files
    python3 docs/make_demo_images.py --check   exit 1 if any file differs from what this script draws

Every number on the charts is computed here, with the package's own functions,
from the files in examples/ (and, for the noise-free profile, from
route_planner/synthetic.py). None is typed in by hand. Standard library only.
"""

from __future__ import annotations

import argparse
import math
import os
import sys
from typing import Callable, List, Optional, Sequence, Tuple
from xml.sax.saxutils import escape

DOCS = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(DOCS)
if REPO not in sys.path:
    sys.path.insert(0, REPO)

from route_planner import cli, synthetic  # noqa: E402
from route_planner.compare import compare_routes  # noqa: E402
from route_planner.elevation import HYSTERESIS_M, SMOOTH_WINDOW_M, smoothed_profile, summarize, turning_points  # noqa: E402
from route_planner.geo import M_PER_FOOT, M_PER_MILE, LocalProjection  # noqa: E402
from route_planner.gpx import Route, load_route  # noqa: E402
from route_planner.pace import fit, load_rides  # noqa: E402
from route_planner.surface import Limits  # noqa: E402

IMAGES = os.path.join(DOCS, "images")
LOOP = "examples/example-loop.gpx"
ROUTED = "examples/example-loop-routed.geojson"
RIDES = "examples/reference-rides.csv"

BLUE = "#1f6feb"
AMBER = "#bf8700"
GREY = "#59636e"
INK = "#1f2328"
MUTED = "#59636e"
GRID = "#eaeef2"
AXIS = "#d0d7de"
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif"
WIDTH = 960

Point = Tuple[float, float]


# --- small SVG toolkit ---------------------------------------------------------


def num(v: float) -> str:
    """A coordinate with one decimal and no negative zero."""
    s = f"{v:.1f}"
    return "0.0" if s == "-0.0" else s


def text_width(s: str, size: float) -> float:
    """Rough width of sans-serif text, for placing labels."""
    return 0.47 * size * len(s)


class Svg:
    def __init__(self, height: int, title: str, subtitle: str, desc: str) -> None:
        self.height = height
        self.title = title
        self.subtitle = subtitle
        self.desc = desc
        self.body: List[str] = []
        self.defs: List[str] = []

    def add(self, s: str) -> None:
        self.body.append(s)

    def text(self, x: float, y: float, s: str, size: int = 12, color: str = INK, anchor: str = "start",
             weight: Optional[str] = None, halo: bool = False) -> None:
        attrs = [f'x="{num(x)}"', f'y="{num(y)}"', f'font-size="{size}"', f'fill="{color}"']
        if anchor != "start":
            attrs.append(f'text-anchor="{anchor}"')
        if weight:
            attrs.append(f'font-weight="{weight}"')
        if halo:
            attrs.append('stroke="#ffffff" stroke-width="4" stroke-linejoin="round" paint-order="stroke"')
        self.add(f"<text {' '.join(attrs)}>{escape(s)}</text>")

    def line(self, x1: float, y1: float, x2: float, y2: float, color: str, width: float = 1.0) -> None:
        self.add(f'<line x1="{num(x1)}" y1="{num(y1)}" x2="{num(x2)}" y2="{num(y2)}" stroke="{color}" stroke-width="{width:g}"/>')

    def rect(self, x: float, y: float, w: float, h: float, fill: str = "none", stroke: Optional[str] = None,
             opacity: Optional[float] = None) -> None:
        extra = f' stroke="{stroke}" stroke-width="1"' if stroke else ""
        extra += f' fill-opacity="{opacity:g}"' if opacity is not None else ""
        self.add(f'<rect x="{num(x)}" y="{num(y)}" width="{num(w)}" height="{num(h)}" fill="{fill}"{extra}/>')

    def polyline(self, pts: Sequence[Point], color: str, width: float, opacity: Optional[float] = None,
                 clip: Optional[str] = None) -> None:
        pts = thin(pts)
        if len(pts) < 2:
            return
        d = " ".join(f"{num(x)},{num(y)}" for x, y in pts)
        extra = f' stroke-opacity="{opacity:g}"' if opacity is not None else ""
        extra += f' clip-path="url(#{clip})"' if clip else ""
        self.add(f'<polyline points="{d}" fill="none" stroke="{color}" stroke-width="{width:g}" '
                 f'stroke-linejoin="round" stroke-linecap="round"{extra}/>')

    def circle(self, x: float, y: float, r: float, fill: str, ring: bool = True) -> None:
        extra = ' stroke="#ffffff" stroke-width="2"' if ring else ""
        self.add(f'<circle cx="{num(x)}" cy="{num(y)}" r="{r:g}" fill="{fill}"{extra}/>')

    def clip(self, name: str, x: float, y: float, w: float, h: float) -> str:
        self.defs.append(f'<clipPath id="{name}"><rect x="{num(x)}" y="{num(y)}" width="{num(w)}" height="{num(h)}"/></clipPath>')
        return name

    def swatch(self, x: float, y: float, color: str, width: float, label: str, opacity: Optional[float] = None) -> float:
        """A short line in a series colour followed by its label; returns the x after it."""
        extra = f' stroke-opacity="{opacity:g}"' if opacity is not None else ""
        self.add(f'<line x1="{num(x)}" y1="{num(y - 4)}" x2="{num(x + 22)}" y2="{num(y - 4)}" stroke="{color}" '
                 f'stroke-width="{width:g}"{extra}/>')
        self.text(x + 30, y, label, 13)
        return x + 30 + text_width(label, 13) + 24

    def render(self) -> str:
        for line in (self.title, self.subtitle):
            if 32 + text_width(line, 13) > WIDTH - 24:
                raise SystemExit(f"text too long for the image: {line!r}")
        head = [
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{self.height}" '
            f'viewBox="0 0 {WIDTH} {self.height}" role="img" aria-labelledby="title desc">',
            f'<title id="title">{escape(self.title)}</title>',
            f'<desc id="desc">{escape(self.desc)}</desc>',
        ]
        if self.defs:
            head.append("<defs>" + "".join(self.defs) + "</defs>")
        head.append(f'<rect x="0.5" y="0.5" width="{WIDTH - 1}" height="{self.height - 1}" rx="6" fill="#ffffff" stroke="{AXIS}"/>')
        head.append(f'<g font-family="{FONT}">')
        head.append(f'<text x="32" y="38" font-size="17" font-weight="600" fill="{INK}">{escape(self.title)}</text>')
        head.append(f'<text x="32" y="62" font-size="13" fill="{MUTED}">{escape(self.subtitle)}</text>')
        return "\n".join(head + self.body + ["</g>", "</svg>"]) + "\n"


def thin(pts: Sequence[Point], min_px: float = 0.8) -> List[Point]:
    """Drop points closer than ``min_px`` to the last one kept (the ends are kept)."""
    if len(pts) <= 2:
        return list(pts)
    out = [pts[0]]
    for p in pts[1:-1]:
        if math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) >= min_px:
            out.append(p)
    out.append(pts[-1])
    return out


def scale(d0: float, d1: float, r0: float, r1: float) -> Callable[[float], float]:
    k = (r1 - r0) / (d1 - d0)
    return lambda v: r0 + (v - d0) * k


def nice_ticks(lo: float, hi: float, count: int = 5) -> List[float]:
    raw = (hi - lo) / max(1, count)
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    first = math.ceil(lo / step - 1e-9) * step
    out = []
    v = first
    while v <= hi + 1e-9:
        out.append(round(v, 10))
        v += step
    return out


def nice_range(lo: float, hi: float, count: int = 5) -> List[float]:
    """Round ticks that cover ``lo`` to ``hi`` (the first at or below lo, the last at or above hi)."""
    raw = (hi - lo) / max(1, count)
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    first = math.floor(lo / step + 1e-9) * step
    last = math.ceil(hi / step - 1e-9) * step
    return [round(first + i * step, 10) for i in range(int(round((last - first) / step)) + 1)]


def axes(svg: Svg, x0: float, y0: float, w: float, h: float, xticks, yticks, sx, sy, xfmt, yfmt,
         xlabel: str, ylabel: Optional[str] = None) -> None:
    """Muted grid, tick labels and axis titles for a plot box (x0, y0, w, h)."""
    for t in yticks:
        y = sy(t)
        svg.line(x0, y, x0 + w, y, GRID)
        svg.text(x0 - 8, y + 4, yfmt(t), 12, MUTED, "end")
    for t in xticks:
        x = sx(t)
        svg.line(x, y0, x, y0 + h, GRID)
        svg.text(x, y0 + h + 18, xfmt(t), 12, MUTED, "middle")
    svg.line(x0, y0 + h, x0 + w, y0 + h, AXIS)
    svg.text(x0 + w / 2, y0 + h + 38, xlabel, 12, MUTED, "middle")
    if ylabel:
        svg.add(f'<text transform="translate({num(x0 - 50)},{num(y0 + h / 2)}) rotate(-90)" font-size="12" '
                f'fill="{MUTED}" text-anchor="middle">{escape(ylabel)}</text>')


def spread(ys: List[float], gap: float) -> List[float]:
    """Move label positions apart so neighbours are at least ``gap`` apart (order kept)."""
    order = sorted(range(len(ys)), key=lambda i: ys[i])
    out = list(ys)
    for a, b in zip(order, order[1:]):
        if out[b] - out[a] < gap:
            out[b] = out[a] + gap
    return out


def ft(metres: float) -> str:
    return f"{metres / M_PER_FOOT:,.0f} ft"


def load(path: str) -> Route:
    route = load_route(os.path.join(REPO, path))
    route.source = path  # never show where the repository is on disk
    return route


# --- 1. elevation smoothing ----------------------------------------------------

ZOOM_MI = (0.5, 1.0)  # a flat stretch of the example loop, where all climbing is noise


def counted_climb(values: Sequence[float]) -> List[float]:
    """Climbing counted so far at each sample, as the hysteresis count adds it up.

    Within each rising leg between two turning points the count follows the
    profile up to the leg's top; falling legs add nothing. The last value is
    the tool's smoothed gain.
    """
    pivots = turning_points(values, HYSTERESIS_M)
    out = [0.0] * len(values)
    total = 0.0
    for a, b in zip(pivots, pivots[1:]):
        rising = values[b] > values[a]
        best = 0.0
        for i in range(a, b + 1):
            if rising:
                best = max(best, values[i] - values[a])
            out[i] = total + best
        total += max(0.0, values[b] - values[a])
    for i in range(pivots[-1], len(values)):
        out[i] = total
    return out


def running_rises(values: Sequence[float]) -> List[float]:
    """Point-to-point sum of rises so far (no smoothing)."""
    out = [0.0]
    for a, b in zip(values, values[1:]):
        out.append(out[-1] + max(0.0, b - a))
    return out


def elevation_svg() -> str:
    route = load(LOOP)
    cum = route.cumulative_m()
    ele = [p.ele for p in route.points]
    if any(e is None for e in ele):
        raise SystemExit(f"{LOOP}: every point should have an elevation")
    summ = summarize(cum, ele)
    dists, smooth = smoothed_profile(cum, ele)
    truth = synthetic.example_loop()
    if len(truth.true_ele) != len(ele):
        raise SystemExit(f"{LOOP} does not match synthetic.example_loop(); regenerate the examples")
    true_ele = truth.true_ele

    raw_cum = running_rises(ele)
    true_cum = running_rises(true_ele)
    smooth_cum = counted_climb(smooth)
    true_gain_ft = synthetic.true_climbs_ft()["example-loop.gpx"]
    # The curves must end at the totals `analyze` and `demo-files` print.
    if not (abs(raw_cum[-1] - summ.raw_gain_m) < 1e-6 and abs(smooth_cum[-1] - summ.gain_m) < 1e-6
            and abs(true_cum[-1] / M_PER_FOOT - true_gain_ft) < 1e-6):
        raise SystemExit("the climbing curves do not end at the totals the tool reports")

    mi = [d / M_PER_MILE for d in cum]
    smi = [d / M_PER_MILE for d in dists]
    to_ft = 1 / M_PER_FOOT
    total_mi = mi[-1]
    raw_label = f"Raw points: {ft(summ.raw_gain_m)}"
    smooth_label = f"Smoothed: {ft(summ.gain_m)}"
    true_label = f"True: {true_gain_ft:,.0f} ft"

    svg = Svg(
        640,
        "Smoothing removes climbing that GPS noise adds",
        f"Example loop, {total_mi:.1f} mi, with ±{synthetic.ELE_NOISE_M:g} m of noise on every elevation. "
        f"Climbing counted: raw {ft(summ.raw_gain_m)}, smoothed {ft(summ.gain_m)}, true {true_gain_ft:,.0f} ft.",
        "Elevation profile of the synthetic example loop: the raw noisy points, the profile smoothed by the tool "
        "and the true noise-free profile, with a zoom on a flat stretch and the climbing counted along the loop.",
    )
    x = 32
    x = svg.swatch(x, 92, GREY, 1.5, f"Raw points (±{synthetic.ELE_NOISE_M:g} m noise)")
    x = svg.swatch(x, 92, BLUE, 2, f"Smoothed by the tool ({SMOOTH_WINDOW_M:g} m average, {HYSTERESIS_M:g} m hysteresis)")
    svg.swatch(x, 92, AMBER, 4, "True profile")

    # Top: the whole profile.
    x0, y0, w, h = 82, 128, 846, 170
    all_ft = [e * to_ft for e in ele + true_ele + smooth]
    yt = nice_range(min(all_ft), max(all_ft), 4)
    sx = scale(0, total_mi, x0, x0 + w)
    sy = scale(yt[0], yt[-1], y0 + h, y0)
    svg.text(x0, y0 - 12, "Elevation along the loop", 13, INK, weight="600")
    svg.text(x0 + 166, y0 - 12, "(at this scale the three lines overlap)", 12, MUTED)
    za, zb = ZOOM_MI
    svg.rect(sx(za), y0, sx(zb) - sx(za), h, GREY, opacity=0.10)
    axes(svg, x0, y0, w, h, nice_ticks(0, total_mi, 9), yt, sx, sy, lambda t: f"{t:g}",
         lambda t: f"{t:,.0f}", "miles", "feet")
    svg.text(sx(zb) + 6, y0 + 16, "zoom below", 12, MUTED)
    svg.polyline([(sx(m), sy(e * to_ft)) for m, e in zip(mi, true_ele)], AMBER, 4)
    svg.polyline([(sx(m), sy(e * to_ft)) for m, e in zip(mi, ele)], GREY, 1)
    svg.polyline([(sx(m), sy(e * to_ft)) for m, e in zip(smi, smooth)], BLUE, 1.5)

    # Bottom left: zoom on a flat stretch.
    x0, y0, w, h = 82, 412, 360, 150
    keep = [i for i, m in enumerate(mi) if za <= m <= zb]
    skeep = [i for i, m in enumerate(smi) if za <= m <= zb]
    zvals = [ele[i] * to_ft for i in keep] + [true_ele[i] * to_ft for i in keep] + [smooth[i] * to_ft for i in skeep]
    yt = nice_range(min(zvals) - 0.5, max(zvals) + 0.5, 4)
    zsx = scale(za, zb, x0, x0 + w)
    zsy = scale(yt[0], yt[-1], y0 + h, y0)
    raw_here = sum(max(0.0, ele[b] - ele[a]) for a, b in zip(keep, keep[1:]))
    true_here = sum(max(0.0, true_ele[b] - true_ele[a]) for a, b in zip(keep, keep[1:]))
    svg.text(x0, y0 - 30, f"Zoom: miles {za:.1f} to {zb:.1f}, flat ground", 13, INK, weight="600")
    svg.text(x0, y0 - 12, f"The raw points add {ft(raw_here)} of climbing here; the true profile adds {ft(true_here)}",
             12, MUTED)
    clip = svg.clip("zoom", x0, y0, w, h)
    axes(svg, x0, y0, w, h, nice_ticks(za, zb, 5), yt, zsx, zsy, lambda t: f"{t:g}",
         lambda t: f"{t:,.0f}", "miles", "feet")
    svg.polyline([(zsx(mi[i]), zsy(true_ele[i] * to_ft)) for i in keep], AMBER, 4, clip=clip)
    svg.polyline([(zsx(mi[i]), zsy(ele[i] * to_ft)) for i in keep], GREY, 1, clip=clip)
    for i in keep:
        svg.circle(zsx(mi[i]), zsy(ele[i] * to_ft), 2, GREY, ring=False)
    svg.polyline([(zsx(smi[i]), zsy(smooth[i] * to_ft)) for i in skeep], BLUE, 2, clip=clip)

    # Bottom right: climbing counted along the loop.
    x0, y0, w, h = 552, 412, 250, 150
    top = max(raw_cum[-1], smooth_cum[-1], true_cum[-1]) * to_ft
    yt = nice_ticks(0, top, 4)
    csx = scale(0, total_mi, x0, x0 + w)
    csy = scale(0, max(yt[-1], top), y0 + h, y0)
    svg.text(x0, y0 - 30, "Climbing counted along the loop", 13, INK, weight="600")
    svg.text(x0, y0 - 12, "Raw points count noise as climbing", 12, MUTED)
    axes(svg, x0, y0, w, h, nice_ticks(0, total_mi, 4), yt, csx, csy, lambda t: f"{t:g}",
         lambda t: f"{t:,.0f}", "miles", "feet")
    svg.polyline([(csx(m), csy(v * to_ft)) for m, v in zip(mi, true_cum)], AMBER, 4)
    svg.polyline([(csx(m), csy(v * to_ft)) for m, v in zip(mi, raw_cum)], GREY, 2)
    svg.polyline([(csx(m), csy(v * to_ft)) for m, v in zip(smi, smooth_cum)], BLUE, 2)
    ends = [csy(raw_cum[-1] * to_ft), csy(smooth_cum[-1] * to_ft), csy(true_cum[-1] * to_ft)]
    labels = [raw_label, smooth_label, true_label]
    placed = spread(ends, 16)
    for yy, label in zip(placed, labels):
        svg.text(x0 + w + 10, yy + 4, label, 12, INK)
    return svg.render()


# --- 2. pace model ------------------------------------------------------------


def pace_svg() -> str:
    model = fit(load_rides(os.path.join(REPO, RIDES)))
    rows = model.residuals
    n = model.n_rides
    pct = model.loo_rms_pct / 100.0

    within = (abs(model.a_min_per_mile - synthetic.TRUE_A) <= model.se_a
              and abs(model.b_min_per_100ft - synthetic.TRUE_B) <= model.se_b)
    svg = Svg(
        600,
        "A pace model fitted to the rider's own rides",
        f"{n} invented rides: minutes = {synthetic.TRUE_A:.1f} × miles + {synthetic.TRUE_B:.1f} × "
        f"(feet climbed / 100) plus up to {100 * synthetic.RIDE_NOISE:g}% noise."
        + (" The fit recovers both terms within one standard error." if within else ""),
        "Predicted against actual moving time for the 12 synthetic reference rides, and the leave-one-out error "
        "of each ride, with the fitted coefficients, their standard errors and the leave-one-out error.",
    )

    # Left: predicted vs actual on equal scales.
    x0, y0, size = 100, 112, 380
    vals = [r["predicted"] for r in rows] + [r["minutes"] for r in rows]
    ticks = nice_range(0, max(vals), 5)
    hi = ticks[-1]
    sx = scale(0, hi, x0, x0 + size)
    sy = scale(0, hi, y0 + size, y0)
    svg.text(x0, y0 - 18, "Predicted vs actual moving time", 13, INK, weight="600")
    svg.clip("pace", x0, y0, size, size)
    svg.add(f'<polygon points="{num(sx(0))},{num(sy(0))} {num(sx(hi))},{num(sy(hi * (1 + pct)))} '
            f'{num(sx(hi))},{num(sy(hi * (1 - pct)))}" fill="{GREY}" fill-opacity="0.12" clip-path="url(#pace)"/>')
    axes(svg, x0, y0, size, size, ticks, ticks, sx, sy, lambda t: f"{t:g}", lambda t: f"{t:g}",
         "predicted by the fit (minutes)", "actual (minutes)")
    svg.line(sx(0), sy(0), sx(hi), sy(hi), GREY, 1.5)
    for r in rows:
        svg.circle(sx(r["predicted"]), sy(r["minutes"]), 5, BLUE)
    worst = max(rows, key=lambda r: abs(r["residual"]))
    svg.text(sx(worst["predicted"]) - 10, sy(worst["minutes"]) + 4,
             f"{worst['name']}: {worst['minutes']:.0f} min, predicted {worst['predicted']:.0f}", 12, INK, "end", halo=True)
    # A key for the reference line and band, in the empty corner below the line.
    kx, ky = x0 + size * 0.50, y0 + size - 52
    svg.line(kx, ky - 4, kx + 22, ky - 4, GREY, 1.5)
    svg.text(kx + 30, ky, "actual = predicted", 12, MUTED)
    svg.rect(kx, ky + 12, 22, 10, GREY, opacity=0.12)
    svg.text(kx + 30, ky + 22, f"±{100 * pct:.1f}% typical error", 12, MUTED)

    # Right: leave-one-out error of each ride.
    px0, py0, pw = 690, 112, 220
    loo = [100.0 * r["loo_residual"] / r["minutes"] for r in rows]
    lim = max(10.0, math.ceil(max(abs(v) for v in loo) / 5) * 5)
    psx = scale(-lim, lim, px0, px0 + pw)
    row_h = size / n
    ph = row_h * n
    svg.text(px0 - 140, py0 - 18, "Leave-one-out error of each ride", 13, INK, weight="600")
    svg.rect(psx(-100 * pct), py0, psx(100 * pct) - psx(-100 * pct), ph, GREY, opacity=0.12)
    axes(svg, px0, py0, pw, ph, nice_ticks(-lim, lim, 4), [], psx, None, lambda t: f"{t:+g}%".replace("-", "\u2212") if t else "0", None,
         "actual − predicted, % of ride time")
    svg.line(psx(0), py0, psx(0), py0 + ph, GREY, 1)
    for i, (r, v) in enumerate(zip(rows, loo)):
        y = py0 + row_h * (i + 0.5)
        svg.text(px0 - 140, y + 4, r["name"], 12, INK)
        svg.text(px0 - 84, y + 4, f"{r['miles']:g} mi, {r['climb_ft']:,.0f} ft", 12, MUTED)
        svg.line(psx(0), y, psx(v), y, BLUE, 2)
        svg.circle(psx(v), y, 4.5, BLUE)
    svg.text(psx(100 * pct) + 6, py0 + row_h * 0.5 + 4, f"RMS {100 * pct:.1f}%", 12, MUTED)

    svg.text(32, 562,
             f"Fit: a = {model.a_min_per_mile:.2f} min per flat mile (standard error {model.se_a:.2f}), "
             f"b = {model.b_min_per_100ft:.2f} min per 100 ft climbed (standard error {model.se_b:.2f}).", 13, INK)
    svg.text(32, 582,
             f"Leave-one-out error: RMSE {model.loo_rmse_min:.1f} min; RMS relative error {model.loo_rms_pct:.1f}% "
             "of ride time.", 13, INK)
    return svg.render()


# --- 3. plan vs routed ---------------------------------------------------------


def cum_xy(line: Sequence[Point]) -> List[float]:
    out = [0.0]
    for (x1, y1), (x2, y2) in zip(line, line[1:]):
        out.append(out[-1] + math.hypot(x2 - x1, y2 - y1))
    return out


def sub_line(line: Sequence[Point], cum: Sequence[float], a: float, b: float) -> List[Point]:
    """The part of ``line`` from distance ``a`` to ``b`` along it, ends interpolated."""

    def point_at(s: float) -> Point:
        for i in range(1, len(cum)):
            if cum[i] >= s:
                t = (s - cum[i - 1]) / (cum[i] - cum[i - 1]) if cum[i] > cum[i - 1] else 0.0
                (x1, y1), (x2, y2) = line[i - 1], line[i]
                return x1 + t * (x2 - x1), y1 + t * (y2 - y1)
        return line[-1]

    inner = [p for p, s in zip(line, cum) if a < s < b]
    return [point_at(a)] + inner + [point_at(b)]


def compare_svg() -> str:
    planned, routed = load(LOOP), load(ROUTED)
    c = compare_routes(planned, routed)
    flags = cli.screen_data(planned, Limits())
    d = cli.compare_data(planned, routed, c, flags)
    if len(d["skipped"]) != 1 or len(d["added"]) != 1 or len(d["skipped"][0]["plan_flags_inside"]) != 1:
        raise SystemExit("the chart expects one skipped stretch with one flagged stretch inside, and one added stretch")
    skip, add = d["skipped"][0], d["added"][0]
    flag = skip["plan_flags_inside"][0]

    # The same projection compare_routes uses: centred on both routes.
    proj = LocalProjection.around([(p.lat, p.lon) for r in (planned, routed) for p in r.points])
    line_a = [proj.to_xy(p.lat, p.lon) for p in planned.points]
    line_b = [proj.to_xy(p.lat, p.lon) for p in routed.points]
    skip_xy = sub_line(line_a, cum_xy(line_a), skip["start_m"], skip["end_m"])
    add_xy = sub_line(line_b, cum_xy(line_b), add["start_m"], add["end_m"])
    flag_xy = sub_line(line_a, planned.cumulative_m(), flag["start_m"], flag["end_m"])

    svg = Svg(
        530,
        "The routed file leaves the plan",
        f"The lengths agree ({100 * d['length_diff_share']:+.1f}%), yet the routed version skips "
        f"{skip['length_m'] / M_PER_MILE:.2f} mi of the plan, including its one flagged stretch. Grid: 1 km.",
        "Plan view of the synthetic example loop and the version a router returned, drawn with the tool's own "
        "projection, with the stretch where they part highlighted and labelled as the compare command reports it.",
    )
    x = 32
    x = svg.swatch(x, 92, GREY, 6, "Plan", opacity=0.35)
    x = svg.swatch(x, 92, BLUE, 2, "Routed version")
    x = svg.swatch(x, 92, AMBER, 4, "Part of the plan the routed version does not follow")
    svg.swatch(x, 92, AMBER, 12, "Flagged stretch of the plan", opacity=0.25)

    def draw(panel: Tuple[float, float, float, float], box: Tuple[float, float, float, float], name: str,
             detail: bool) -> Callable[[float, float], Point]:
        px, py, pw, ph = panel
        bx0, by0, bx1, by1 = box
        k = min(pw / (bx1 - bx0), ph / (by1 - by0))
        cx, cy = (bx0 + bx1) / 2, (by0 + by1) / 2

        def to(xm: float, ym: float) -> Point:
            return px + pw / 2 + (xm - cx) * k, py + ph / 2 - (ym - cy) * k

        clip = svg.clip(name, px, py, pw, ph)
        for g in range(int(math.floor((cx - pw / 2 / k) / 1000)), int(math.ceil((cx + pw / 2 / k) / 1000)) + 1):
            gx = to(g * 1000, 0)[0]
            if px < gx < px + pw:
                svg.line(gx, py, gx, py + ph, GRID)
        for g in range(int(math.floor((cy - ph / 2 / k) / 1000)), int(math.ceil((cy + ph / 2 / k) / 1000)) + 1):
            gy = to(0, g * 1000)[1]
            if py < gy < py + ph:
                svg.line(px, gy, px + pw, gy, GRID)
        svg.rect(px, py, pw, ph, stroke=AXIS)
        svg.polyline([to(*p) for p in line_a], GREY, 6, opacity=0.35, clip=clip)
        if detail:
            svg.polyline([to(*p) for p in flag_xy], AMBER, 12, opacity=0.25, clip=clip)
        svg.polyline([to(*p) for p in skip_xy], AMBER, 4, clip=clip)
        svg.polyline([to(*p) for p in line_b], BLUE, 2, clip=clip)
        return to

    # Left: the whole loop.
    xs = [p[0] for p in line_a + line_b]
    ys = [p[1] for p in line_a + line_b]
    pad = 400.0
    left = (32, 132, 392, 300)
    to_l = draw(left, (min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad), "whole", False)
    svg.text(left[0], left[1] - 10, "Whole loop", 13, INK, weight="600")
    sx0, sy0 = to_l(*line_a[0])
    svg.circle(sx0, sy0, 4.5, INK)
    svg.text(sx0 + 8, sy0 + 16, "start", 12, MUTED, halo=True)

    # The zoom box: both stretches with a margin, in the right panel's shape.
    right = (444, 132, 484, 300)
    zx = [p[0] for p in skip_xy + add_xy]
    zy = [p[1] for p in skip_xy + add_xy]
    margin = 350.0
    bx0, bx1 = min(zx) - margin, max(zx) + margin
    by0, by1 = min(zy) - margin, max(zy) + margin
    aspect = right[2] / right[3]
    if (bx1 - bx0) / (by1 - by0) < aspect:
        grow = ((by1 - by0) * aspect - (bx1 - bx0)) / 2
        bx0, bx1 = bx0 - grow, bx1 + grow
    else:
        grow = ((bx1 - bx0) / aspect - (by1 - by0)) / 2
        by0, by1 = by0 - grow, by1 + grow
    (ax, ay), (bx, by) = to_l(bx0, by1), to_l(bx1, by0)
    svg.rect(ax, ay, bx - ax, by - ay, stroke=INK)
    svg.text(ax, ay - 6, "zoom", 12, MUTED, halo=True)

    to_r = draw(right, (bx0, by0, bx1, by1), "detail", True)
    svg.text(right[0], right[1] - 10, "Where they part", 13, INK, weight="600")

    # Labels, worded as the compare command prints them.
    def far_point() -> Point:
        """The point of the routed detour farthest from the plan's skipped stretch."""
        return max(add_xy, key=lambda p: min(math.hypot(p[0] - q[0], p[1] - q[1]) for q in skip_xy))

    rx, ry = to_r(*far_point())
    lines = [f"routed {cli.mile_range(add['start_m'], add['end_m'])},", f"up to {cli.short_dist(add['max_away_m'])} away"]
    half = max(text_width(t, 12) for t in lines) / 2
    rx = min(max(rx, right[0] + 10 + half), right[0] + right[2] - 10 - half)
    svg.text(rx, ry - 30, lines[0], 12, INK, "middle", halo=True)
    svg.text(rx, ry - 14, lines[1], 12, INK, "middle", halo=True)

    pts = [to_r(*p) for p in skip_xy]
    reasons = ", ".join(r.split(" ")[0] for r in flag["reasons"])
    block = [
        f"plan {cli.mile_range(skip['start_m'], skip['end_m'])}, up to {cli.short_dist(skip['max_away_m'])} away,",
        f"includes a flagged stretch, {cli.mile_range(flag['start_m'], flag['end_m'])}:",
        reasons,
    ]
    bx_ = right[0] + 14
    by_ = min(max(p[1] for p in pts) + 34, right[1] + right[3] - 12 - 16 * (len(block) - 1))
    for i, t in enumerate(block):
        svg.text(bx_, by_ + 16 * i, t, 12, INK, halo=True)

    thr = f"{d['threshold_m']:g} m"
    svg.text(32, 476, f"compare: within {thr} of the other route, {cli.pct(d['planned_within_share'])} of the plan and "
             f"{cli.pct(d['routed_within_share'])} of the routed version. Verdict: CHECK.", 13, INK)
    svg.text(32, 498, "A router can quietly go round a rough, private or closed section, so look at these stretches "
             "before riding the routed file.", 13, MUTED)
    return svg.render()


# --- main --------------------------------------------------------------------

IMAGES_DRAWN = {
    "elevation.svg": elevation_svg,
    "pace.svg": pace_svg,
    "compare.svg": compare_svg,
}


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Draw the demo charts in docs/images/ from the example files.")
    parser.add_argument("--check", action="store_true", help="exit 1 if any image is out of date; write nothing")
    args = parser.parse_args(argv)
    stale = []
    for name, draw in IMAGES_DRAWN.items():
        path = os.path.join(IMAGES, name)
        text = draw()
        try:
            with open(path, encoding="utf-8", newline="") as fh:
                current = fh.read()
        except FileNotFoundError:
            current = None
        if current == text:
            continue
        if args.check:
            stale.append(name)
        else:
            os.makedirs(IMAGES, exist_ok=True)
            with open(path, "w", encoding="utf-8", newline="\n") as fh:
                fh.write(text)
            print(f"wrote docs/images/{name}")
    if stale:
        print("out of date: " + ", ".join(f"docs/images/{s}" for s in stale)
              + "; run python3 docs/make_demo_images.py", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
