"""Command-line interface: ``python3 -m route_planner <command> ...``.

Exit codes: 0 when nothing needs attention; 1 when ``screen`` flags a stretch
or cannot screen most of the route (more than half of it has no way tags), or
``compare`` finds a difference (``report`` follows ``screen``); and 2 for
errors such as a missing or unreadable file. An unexpected internal error is
also reported on a single line and exits with code 2, so it never looks like
a flag.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import unicodedata
from typing import List, Optional, Sequence

from . import __version__
from .compare import (
    DEFAULT_LENGTH_TOLERANCE,
    DEFAULT_MIN_STRETCH_M,
    DEFAULT_THRESHOLD_M,
    SEARCH_CAP_M,
    Comparison,
    compare_routes,
    route_shape,
)
from .elevation import HYSTERESIS_M, RESAMPLE_M, SMOOTH_WINDOW_M, summarize
from .geo import M_PER_FOOT, M_PER_MILE, RouteError
from .gpx import Route, format_waytags, load_route
from .links import (
    DEFAULT_LAYER,
    DEFAULT_PROFILE,
    DEFAULT_SERVER,
    DEFAULT_WEB,
    brouter_api_url,
    brouter_web_url,
    parse_point,
    sample_waypoints,
)
from .pace import PaceModel, fit, format_minutes, load_model, load_rides, predict, save_model
from .surface import SAC_SCALE, SMOOTHNESS, TRACKTYPE, Limits, ScreenResult, screen
from .synthetic import true_climbs_ft, write_examples

TAG_NOTE = (
    "Way tags come from OpenStreetMap and can be missing, out of date or wrong. "
    "Check a ride heatmap or local knowledge before relying on an unfamiliar stretch."
)
# Above this share of untagged distance the screen cannot vouch for the route.
UNSCREENED_SHARE = 0.5

# Control characters (except tab), format characters (bidirectional marks and
# overrides, zero-width characters) and line and paragraph separators. Route
# names, way tags and ride names come from input files, and a shared file could
# otherwise send terminal escape sequences, reorder text or hide it.
_HIDDEN_CATEGORIES = {"Cc", "Cf", "Zl", "Zp"}


def printable(text: str) -> str:
    """``text`` with control and invisible characters removed, for terminal output."""
    return "".join(c for c in text if c == "\t" or unicodedata.category(c) not in _HIDDEN_CATEGORIES)


# --- formatting helpers -----------------------------------------------------


def mi(meters: float) -> str:
    return f"{meters / M_PER_MILE:.1f} mi"


def mi_km(meters: float) -> str:
    return f"{meters / M_PER_MILE:.1f} mi ({meters / 1000:.1f} km)"


def ft(meters: float) -> str:
    return f"{meters / M_PER_FOOT:,.0f} ft"


def short_dist(meters: float) -> str:
    if math.isinf(meters):
        return f"more than {SEARCH_CAP_M / 1000:g} km"
    return f"{meters:,.0f} m" if meters < 1000 else mi(meters)


def mile_range(start_m: float, end_m: float) -> str:
    """``"mile 7.08 to 7.64 (0.56 mi)"``.

    The length is the difference of the two rounded ends, so the printed
    numbers always add up (it can differ from the exact length by 0.01 mi).
    """
    start, end = round(start_m / M_PER_MILE, 2), round(end_m / M_PER_MILE, 2)
    return f"mile {start:.2f} to {end:.2f} ({max(0.0, end - start):.2f} mi)"


def pct(share: float) -> str:
    return f"{100 * share:.0f}%"


def _grade_label(lo: Optional[float], hi: Optional[float]) -> str:
    if lo is None:
        return f"below {hi:g}%"
    if hi is None:
        return f"{lo:g}% and up"
    return f"{lo:g} to {hi:g}%"


def _finite(x):
    if isinstance(x, float) and not math.isfinite(x):
        return None
    return x


def _clean(obj):
    """Make a structure JSON-safe (no NaN or infinity)."""
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clean(v) for v in obj]
    return _finite(obj)


# --- analyze ----------------------------------------------------------------


def analyze_data(route: Route) -> dict:
    cum = route.cumulative_m()
    ele = [p.ele for p in route.points]
    summ = summarize(cum, ele)
    shape = route_shape(route)
    data = {
        "name": route.name,
        "file": route.source,
        "points": len(route.points),
        "elevations_ignored": route.ignored_ele,
        "distance_m": cum[-1],
        "distance_mi": cum[-1] / M_PER_MILE,
        "shape": {
            "kind": shape.kind,
            "start_end_gap_m": shape.start_end_gap_m,
            "retraced_share": shape.retraced_share,
        },
        "elevation": None,
    }
    if summ is not None:
        lc = summ.longest_climb
        data["elevation"] = {
            "method": {
                "resample_m": RESAMPLE_M,
                "moving_average_m": SMOOTH_WINDOW_M,
                "hysteresis_m": HYSTERESIS_M,
            },
            "points_with_elevation": summ.points_with_ele,
            "gain_m": summ.gain_m,
            "loss_m": summ.loss_m,
            "gain_ft": summ.gain_m / M_PER_FOOT,
            "raw_gain_m": summ.raw_gain_m,
            "raw_loss_m": summ.raw_loss_m,
            "min_m": summ.min_m,
            "max_m": summ.max_m,
            "grade_histogram": summ.histogram,
            "climbs": [
                {"start_m": c.start_m, "end_m": c.end_m, "gain_m": c.gain_m, "avg_grade": c.avg_grade}
                for c in summ.climbs
            ],
            "longest_climb": None
            if lc is None
            else {"start_m": lc.start_m, "end_m": lc.end_m, "gain_m": lc.gain_m, "avg_grade": lc.avg_grade},
            "steepest_200m_grade": summ.steepest_grade,
            "steepest_200m_start_m": summ.steepest_at_m,
        }
    return data


def analyze_text(d: dict) -> List[str]:
    out = [d["name"]]
    e = d["elevation"]
    with_ele = e["points_with_elevation"] if e else 0
    out.append(f"  file            {d['file']}")
    ignored = d.get("elevations_ignored") or 0
    note = f"; {ignored:,} unreadable or implausible elevations ignored" if ignored else ""
    out.append(f"  points          {d['points']:,} ({with_ele:,} with elevation{note})")
    out.append(f"  distance        {mi_km(d['distance_m'])}")
    s = d["shape"]
    out.append(
        f"  shape           {s['kind']} (start to end {short_dist(s['start_end_gap_m'])}; "
        f"{pct(s['retraced_share'])} of the distance ridden both ways)"
    )
    if e is None:
        out.append("  elevation       none in this file, so no climbing, grades or time prediction")
        return out
    out.append(f"  climbing        {ft(e['gain_m'])} up, {ft(e['loss_m'])} down (smoothed)")
    out.append(f"                  raw point-to-point sum: {ft(e['raw_gain_m'])} up, {ft(e['raw_loss_m'])} down")
    out.append(f"  elevation       {ft(e['min_m'])} to {ft(e['max_m'])}")
    lc = e["longest_climb"]
    if lc:
        out.append(
            f"  longest climb   {mile_range(lc['start_m'], lc['end_m'])}, "
            f"+{ft(lc['gain_m'])} at {100 * lc['avg_grade']:.1f}%"
        )
    else:
        out.append("  longest climb   none (no stretch holds 2% or more)")
    if e["steepest_200m_grade"] is not None:
        out.append(
            f"  steepest 200 m  {100 * e['steepest_200m_grade']:.1f}% from mile "
            f"{e['steepest_200m_start_m'] / M_PER_MILE:.1f}"
        )
    out.append("")
    out.append("  Grade histogram (share of distance)")
    for b in e["grade_histogram"]:
        bar = "#" * int(round(50 * b["share"]))
        out.append(f"    {_grade_label(b['low_pct'], b['high_pct']):<14}{mi(b['distance_m']):>9}  {pct(b['share']):>4}  {bar}")
    m = e["method"]
    out.append("")
    out.append(
        f"  Smoothing: resampled every {m['resample_m']:g} m, {m['moving_average_m']:g} m centered moving "
        f"average, {m['hysteresis_m']:g} m hysteresis on gain and loss."
    )
    return out


# --- screen -----------------------------------------------------------------


def screen_data(route: Route, limits: Limits) -> dict:
    res = screen(route, limits)
    return _screen_dict(route, res, limits)


def _screen_dict(route: Route, res: ScreenResult, limits: Limits) -> dict:
    total = res.total_m or 1.0
    return {
        "name": route.name,
        "file": route.source,
        "limits": limits.describe(),
        "distance_m": res.total_m,
        "surface": {
            c: {"distance_m": res.class_m[c], "share": res.class_m[c] / total, "assumed_m": res.assumed_m[c]}
            for c in res.class_m
        },
        "untagged_m": res.untagged_m,
        "untagged_share": res.untagged_m / total,
        "mostly_unscreened": res.untagged_m / total > UNSCREENED_SHARE,
        "flagged": [
            {"start_m": f.start_m, "end_m": f.end_m, "length_m": f.length_m, "reasons": f.reasons, "tags": f.tags}
            for f in res.flagged
        ],
        "flagged_m": res.flagged_m,
        "unrecognized_values": res.unrecognized,
    }


def screen_text(d: dict) -> List[str]:
    out = [f"Surface and difficulty screen: {d['name']}"]
    out.append(f"  limits: {d['limits']}")
    out.append("")
    if d["untagged_share"] >= 0.999:
        out.append("  This file carries no way tags, so the route could not be screened.")
        out.append("  Export the route from a router that includes them (for example BRouter GeoJSON).")
        return out
    out.append(f"  Surface mix (of {mi(d['distance_m'])})")
    for c, v in d["surface"].items():
        note = ""
        if c == "unknown" and d["untagged_m"] > 0:
            note = f"  {mi(d['untagged_m'])} has no way tags"
        elif v["assumed_m"] > 0:
            note = f"  {mi(v['assumed_m'])} of it assumed from the way type (no surface tag)"
        out.append(f"    {c:<8}{mi(v['distance_m']):>9}  {pct(v['share']):>4}{note}")
    out.append("")
    flagged = d["flagged"]
    if not flagged:
        out.append("  Flagged stretches: none above your limits.")
    else:
        out.append(f"  Flagged stretches ({len(flagged)}, {mi(d['flagged_m'])} in total)")
        for f in flagged:
            out.append(f"    {mile_range(f['start_m'], f['end_m'])}: " + "; ".join(f["reasons"]))
            out.append("      tags: " + format_waytags(f["tags"]))
    if d["unrecognized_values"]:
        out.append("  Values not on the scales this tool knows (not checked): " + ", ".join(d["unrecognized_values"]))
    if d["mostly_unscreened"]:
        out.append(
            f"  {pct(d['untagged_share'])} of the route has no way tags, so most of it could not be screened."
        )
    out.append("")
    out.append("  " + TAG_NOTE)
    return out


def screen_needs_attention(d: dict) -> bool:
    """Exit code 1 for screen and report: something flagged, or mostly unscreened."""
    return bool(d["flagged"]) or d["mostly_unscreened"]


# --- pace -------------------------------------------------------------------


def fit_text(model: PaceModel, source: str) -> List[str]:
    out = [f"Pace model from {model.n_rides} reference rides ({source})"]
    out.append(f"  minutes = {model.a_min_per_mile:.2f} x miles + {model.b_min_per_100ft:.2f} x (feet climbed / 100)")
    se_a = f" (standard error {model.se_a:.2f})" if model.se_a is not None else ""
    se_b = f" (standard error {model.se_b:.2f})" if model.se_b is not None else ""
    speed = f", about {60.0 / model.a_min_per_mile:.1f} mph" if model.a_min_per_mile > 0 else ""
    out.append(f"  a = {model.a_min_per_mile:.2f} min per mile on the flat{speed}{se_a}")
    out.append(f"  b = {model.b_min_per_100ft:.2f} min per 100 ft climbed{se_b}")
    if math.isfinite(model.loo_rmse_min):
        out.append(
            f"  error: RMSE {model.rmse_min:.1f} min in the fit; leave-one-out RMSE {model.loo_rmse_min:.1f} min, "
            f"RMS relative error {model.loo_rms_pct:.1f}%"
        )
    else:
        out.append(f"  error: RMSE {model.rmse_min:.1f} min in the fit; leave-one-out error undefined")
    out.append("")
    out.append(f"  {'ride':<22}{'miles':>7}{'climb ft':>10}{'actual':>9}{'model':>9}{'residual':>10}")
    for r in model.residuals:
        out.append(
            f"  {str(r['name'])[:21]:<22}{r['miles']:>7.1f}{r['climb_ft']:>10,.0f}{r['minutes']:>9.0f}"
            f"{r['predicted']:>9.1f}{r['residual']:>+10.1f}"
        )
    out.append("  (minutes; residual = actual - model)")
    for w in model.warnings:
        out.append(f"  warning: {w}")
    return out


def predict_data(route: Route, model: PaceModel) -> dict:
    cum = route.cumulative_m()
    summ = summarize(cum, [p.ele for p in route.points])
    if summ is None:
        raise RouteError(f"{route.source}: no elevation data, so the climbing term cannot be computed")
    miles = cum[-1] / M_PER_MILE
    climb_ft = summ.gain_m / M_PER_FOOT
    p = predict(model, miles, climb_ft)
    return {
        "name": route.name,
        "file": route.source,
        "miles": miles,
        "climb_ft": climb_ft,
        "a_min_per_mile": model.a_min_per_mile,
        "b_min_per_100ft": model.b_min_per_100ft,
        "minutes": p.minutes,
        "typical_error_pct": model.loo_rms_pct,
        "low_minutes": p.low_minutes,
        "high_minutes": p.high_minutes,
        "warnings": p.warnings,
    }


def predict_text(d: dict) -> List[str]:
    out = [f"Predicted moving time: {d['name']}"]
    out.append(
        f"  {d['miles']:.1f} mi and {d['climb_ft']:,.0f} ft climbed: "
        f"{d['a_min_per_mile']:.2f} x {d['miles']:.1f} + {d['b_min_per_100ft']:.2f} x {d['climb_ft'] / 100:.1f} "
        f"= {d['minutes']:.0f} min"
    )
    if d["typical_error_pct"] is not None and math.isfinite(d["typical_error_pct"]):
        out.append(
            f"  about {format_minutes(d['minutes'])}; typical error +/- {d['typical_error_pct']:.0f}% "
            f"({format_minutes(d['low_minutes'])} to {format_minutes(d['high_minutes'])})"
        )
    else:
        out.append(f"  about {format_minutes(d['minutes'])}")
    for w in d["warnings"]:
        out.append(f"  warning: {w}")
    out.append("  Moving time only: stops, weather, surface and fatigue are not in the model.")
    return out


def _model_from_args(args) -> PaceModel:
    if args.model:
        return load_model(args.model)
    return fit(load_rides(args.rides))


# --- compare ----------------------------------------------------------------


def compare_data(planned: Route, routed: Route, c: Comparison, plan_flags: Optional[dict]) -> dict:
    def stretch(s, flags=None):
        d = {"start_m": s.start_m, "end_m": s.end_m, "length_m": s.length_m, "max_away_m": s.max_away_m}
        if flags is not None:
            d["plan_flags_inside"] = [
                f for f in flags if f["start_m"] < s.end_m and f["end_m"] > s.start_m
            ]
        return d

    flags = plan_flags["flagged"] if plan_flags else None
    return {
        "planned": {"name": planned.name, "file": planned.source, "distance_m": c.planned_m},
        "routed": {"name": routed.name, "file": routed.source, "distance_m": c.routed_m},
        "length_diff_m": c.length_diff_m,
        "length_diff_share": c.length_diff_share,
        "threshold_m": c.threshold_m,
        "planned_within_share": c.planned_within_share,
        "routed_within_share": c.routed_within_share,
        "skipped": [stretch(s, flags) for s in c.skipped],
        "added": [stretch(s) for s in c.added],
        "max_away_m": c.max_away_m,
        "length_tolerance": c.length_tolerance,
        "ok": c.ok,
    }


def compare_text(d: dict) -> List[str]:
    p, r = d["planned"], d["routed"]
    out = ["Route integrity check"]
    out.append(f"  planned  {p['file']}: {mi(p['distance_m'])}")
    out.append(f"  routed   {r['file']}: {mi(r['distance_m'])}")
    sign = "+" if d["length_diff_m"] >= 0 else "-"
    out.append(
        f"  length difference {sign}{mi(abs(d['length_diff_m']))} ({100 * d['length_diff_share']:+.1f}%; "
        f"tolerance {100 * d['length_tolerance']:.0f}%)"
    )
    thr = f"{d['threshold_m']:g} m"
    out.append(
        f"  within {thr} of the other route: {pct(d['planned_within_share'])} of the plan, "
        f"{pct(d['routed_within_share'])} of the routed version"
    )
    out.append("")
    if d["skipped"]:
        out.append(f"  Parts of the plan the routed version does not follow ({len(d['skipped'])})")
        for s in d["skipped"]:
            out.append(f"    plan {mile_range(s['start_m'], s['end_m'])}, up to {short_dist(s['max_away_m'])} away")
            for f in s.get("plan_flags_inside") or []:
                out.append(
                    f"      includes a flagged stretch of the plan, {mile_range(f['start_m'], f['end_m'])}: "
                    + "; ".join(f["reasons"])
                )
    if d["added"]:
        out.append(f"  Parts of the routed version that are not in the plan ({len(d['added'])})")
        for s in d["added"]:
            out.append(f"    routed {mile_range(s['start_m'], s['end_m'])}, up to {short_dist(s['max_away_m'])} away")
    if d["ok"]:
        out.append(f"  Verdict: OK. The two versions stay within {thr} of each other and their lengths agree.")
    else:
        out.append(
            "  Verdict: CHECK. The routed version departs from the plan. A router can quietly go round a "
            "rough, private or closed section, so look at these stretches before riding the routed file."
        )
    return out


# --- link -------------------------------------------------------------------


DEFAULT_EVERY_MI = 1.0


def link_data(args) -> dict:
    if args.point and args.route:
        raise RouteError("give either a route file or --point values, not both")
    if args.point and (args.count is not None or args.every_mi is not None):
        raise RouteError("--count and --every-mi sample a route file; they do nothing with --point")
    if args.count is not None and args.every_mi is not None:
        raise RouteError("give --count or --every-mi, not both")
    if args.count is not None and args.count < 2:
        raise RouteError("--count must be at least 2")
    if args.point:
        points = [parse_point(t) for t in args.point]
        how = f"{len(points)} waypoints from --point"
    elif args.route:
        route = load_route(args.route)
        every_mi = DEFAULT_EVERY_MI if args.every_mi is None else args.every_mi
        spacing = {"count": args.count} if args.count else {"every_m": every_mi * M_PER_MILE}
        points = sample_waypoints(route, **spacing)
        plain = sample_waypoints(route, include_farthest=False, **spacing)
        if args.count:
            how = f"{len(points)} waypoints along {args.route}: {len(plain)} spread evenly"
        else:
            how = f"{len(points)} waypoints along {args.route}: start, one every {every_mi:g} mi, end"
        if len(points) > len(plain):
            how += ", and the point farthest from the start (so an out-and-back keeps its turnaround)"
    else:
        raise RouteError("give a route file or at least two --point LAT,LON values")
    return {
        "waypoints": [[lat, lon] for lat, lon in points],
        "how": how,
        "brouter_web": brouter_web_url(points, args.profile, args.web_base, args.layer),
        "brouter_server_geojson": brouter_api_url(points, args.profile, args.server_base),
    }


def link_text(d: dict) -> List[str]:
    return [
        d["how"],
        "",
        "View and edit in brouter-web:",
        "  " + d["brouter_web"],
        "",
        "GeoJSON with way tags from a BRouter server (save it, then run screen or compare on it):",
        "  " + d["brouter_server_geojson"],
        "",
        "The links contain the coordinates, so sharing one shares the route.",
    ]


# --- argument parsing -------------------------------------------------------


def _add_limits(p: argparse.ArgumentParser) -> None:
    d = Limits()
    g = p.add_argument_group("rider limits (defaults suit a gravel bike on easy-to-intermediate trails)")
    g.add_argument("--max-mtb-scale", type=float, default=d.max_mtb_scale, metavar="N",
                   help=f"highest mtb:scale allowed, 0 to 6 (default {d.max_mtb_scale:g})")
    g.add_argument("--max-imba", type=int, default=d.max_mtb_imba, metavar="N",
                   help=f"highest mtb:scale:imba allowed, 0 to 4 (default {d.max_mtb_imba})")
    g.add_argument("--worst-smoothness", choices=SMOOTHNESS, default=d.worst_smoothness,
                   help=f"roughest smoothness allowed (default {d.worst_smoothness})")
    g.add_argument("--worst-tracktype", choices=TRACKTYPE, default=d.worst_tracktype,
                   help=f"roughest tracktype allowed (default {d.worst_tracktype})")
    g.add_argument("--worst-sac-scale", choices=SAC_SCALE, default=d.worst_sac_scale,
                   help=f"hardest sac_scale allowed (default {d.worst_sac_scale})")
    g.add_argument("--allow-steps", action="store_true", help="do not flag highway=steps")


def _limits(args) -> Limits:
    return Limits(
        max_mtb_scale=args.max_mtb_scale,
        max_mtb_imba=args.max_imba,
        worst_smoothness=args.worst_smoothness,
        worst_tracktype=args.worst_tracktype,
        worst_sac_scale=args.worst_sac_scale,
        allow_steps=args.allow_steps,
    )


def _positive(text: str) -> float:
    try:
        x = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number") from None
    if not math.isfinite(x) or x <= 0:
        raise argparse.ArgumentTypeError(f"{text!r} must be a positive number")
    return x


def _non_negative(text: str) -> float:
    try:
        x = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number") from None
    if not math.isfinite(x) or x < 0:
        raise argparse.ArgumentTypeError(f"{text!r} must be zero or more")
    return x


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python3 -m route_planner",
        description="Analyze gravel and trail bike routes: distance and climbing, a personal pace "
        "model, surface and difficulty screening from OpenStreetMap way tags, a planned-versus-routed "
        "integrity check and BRouter links. Reads GPX and BRouter-style GeoJSON. No network access.",
        epilog="Exit codes: 0 nothing to flag; 1 something flagged or different, or most of the route "
        "has no way tags to screen; 2 error.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    def add(name: str, help_text: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_text, description=help_text)
        p.add_argument("--json", action="store_true", help="print JSON instead of text")
        return p

    p = add("analyze", "distance, smoothed climbing, grade histogram, longest climb and route shape")
    p.add_argument("route", help="GPX or GeoJSON file")

    p = add("screen", "surface mix and stretches above the rider's limits, from way tags")
    p.add_argument("route", help="GPX or GeoJSON file with way tags")
    _add_limits(p)

    p = add("fit", "fit the pace model to reference rides and show the residuals")
    p.add_argument("rides", help="CSV with name, miles (or km), climb_ft (or climb_m), minutes (or moving_time)")
    p.add_argument("--save", metavar="MODEL.json", help="write the fitted model to this file")

    p = add("predict", "predict moving time for a route from the pace model")
    p.add_argument("route", help="GPX or GeoJSON file with elevation")
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--rides", help="reference rides CSV (fits the model first)")
    src.add_argument("--model", help="model file written by fit --save")

    p = add("compare", "check a routed version of a route against the plan")
    p.add_argument("planned", help="the planned route (GPX or GeoJSON)")
    p.add_argument("routed", help="the version a routing engine returned (GPX or GeoJSON)")
    p.add_argument("--threshold-m", type=_positive, default=DEFAULT_THRESHOLD_M,
                   help=f"how far apart counts as off track, in meters (default {DEFAULT_THRESHOLD_M:g})")
    p.add_argument("--min-stretch-m", type=_non_negative, default=DEFAULT_MIN_STRETCH_M,
                   help=f"ignore off-track stretches shorter than this (default {DEFAULT_MIN_STRETCH_M:g} m)")
    p.add_argument("--length-tolerance-pct", type=_non_negative, default=100 * DEFAULT_LENGTH_TOLERANCE,
                   help=f"allowed length difference (default {100 * DEFAULT_LENGTH_TOLERANCE:g}%%)")
    _add_limits(p)

    p = add("link", "BRouter links from a route's points or from --point values")
    p.add_argument("route", nargs="?", help="GPX or GeoJSON file to sample waypoints from")
    p.add_argument("--point", action="append", metavar="LAT,LON",
                   help="a waypoint; repeat for each one (negative values such as -33.9,151.2 work too)")
    p.add_argument("--every-mi", type=_positive, default=None,
                   help=f"waypoint spacing along the route (default {DEFAULT_EVERY_MI:g} mi)")
    p.add_argument("--count", type=int, help="number of evenly spaced waypoints instead of --every-mi")
    p.add_argument("--profile", default=DEFAULT_PROFILE, help=f"BRouter profile (default {DEFAULT_PROFILE})")
    p.add_argument("--layer", default=DEFAULT_LAYER, help=f"brouter-web map layer (default {DEFAULT_LAYER})")
    p.add_argument("--web-base", default=DEFAULT_WEB, help=f"brouter-web address (default {DEFAULT_WEB})")
    p.add_argument("--server-base", default=DEFAULT_SERVER, help=f"BRouter server address (default {DEFAULT_SERVER})")

    p = add("report", "analyze, screen and (with --rides or --model) predict in one go")
    p.add_argument("route", help="GPX or GeoJSON file")
    src = p.add_mutually_exclusive_group()
    src.add_argument("--rides", help="reference rides CSV")
    src.add_argument("--model", help="model file written by fit --save")
    _add_limits(p)

    p = sub.add_parser("demo-files", help="write the synthetic example files into a folder",
                       description="Write the synthetic example routes and rides (made-up data) into a folder. "
                       "Files of the same names already in the folder are left alone unless --force is given.")
    p.add_argument("folder", help="folder to write into (created if needed)")
    p.add_argument("--force", action="store_true", help="overwrite example files already in the folder")
    return parser


def _emit(args, data: dict, lines: Sequence[str]) -> None:
    if getattr(args, "json", False):
        # json.dumps escapes control characters itself.
        print(json.dumps(_clean(data), indent=2, allow_nan=False))
    else:
        print("\n".join(printable(line).rstrip() for line in lines))


def _same_file(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.abspath(a) == os.path.abspath(b)


def run(args) -> int:
    cmd = args.command
    if cmd == "analyze":
        d = analyze_data(load_route(args.route))
        _emit(args, d, analyze_text(d))
        return 0
    if cmd == "screen":
        limits = _limits(args)
        d = screen_data(load_route(args.route), limits)
        _emit(args, d, screen_text(d))
        return 1 if screen_needs_attention(d) else 0
    if cmd == "fit":
        if args.save and _same_file(args.save, args.rides):
            raise RouteError(f"--save {args.save} would overwrite the rides file; choose another name")
        model = fit(load_rides(args.rides))
        if args.save:
            save_model(model, args.save)
        lines = fit_text(model, args.rides)
        if args.save:
            lines.append(f"  saved to {args.save}")
        _emit(args, model.to_json(), lines)
        return 0
    if cmd == "predict":
        model = _model_from_args(args)
        d = predict_data(load_route(args.route), model)
        _emit(args, d, predict_text(d))
        return 0
    if cmd == "compare":
        planned = load_route(args.planned)
        routed = load_route(args.routed)
        c = compare_routes(planned, routed, args.threshold_m, args.min_stretch_m, args.length_tolerance_pct / 100)
        flags = screen_data(planned, _limits(args)) if planned.has_tags() else None
        d = compare_data(planned, routed, c, flags)
        _emit(args, d, compare_text(d))
        return 0 if c.ok else 1
    if cmd == "link":
        d = link_data(args)
        _emit(args, d, link_text(d))
        return 0
    if cmd == "report":
        route = load_route(args.route)
        a = analyze_data(route)
        s = screen_data(route, _limits(args))
        data = {"analyze": a, "screen": s}
        lines = analyze_text(a) + [""] + screen_text(s)
        if args.rides or args.model:
            model = _model_from_args(args)
            if a["elevation"] is not None:
                pr = predict_data(route, model)
                data["predict"] = pr
                lines += [""] + predict_text(pr)
        _emit(args, data, lines)
        return 1 if screen_needs_attention(s) else 0
    if cmd == "demo-files":
        try:
            written = write_examples(args.folder, overwrite=args.force)
        except OSError as exc:
            raise RouteError(f"cannot write to {args.folder}: {exc.strerror or exc}") from None
        print("wrote " + ", ".join(os.path.basename(w) for w in written) + f" to {args.folder}")
        print("These are synthetic: made-up routes in the open ocean and invented rides.")
        truth = ", ".join(f"{name} {value:,.0f} ft" for name, value in true_climbs_ft().items())
        print(f"Climbing of the noise-free profiles (before +/- 1 m of noise was added): {truth}")
        return 0
    raise RouteError("no command given; run with --help to see the commands")


_LEADING_NUMBER = re.compile(r"^-[\d.]")


def join_negative_points(argv: Sequence[str]) -> List[str]:
    """Turn ``--point -33.9,151.2`` into ``--point=-33.9,151.2``.

    argparse reads a value that starts with ``-`` as an option, so without
    this every southern- or western-hemisphere waypoint would need the
    ``--point=...`` spelling.
    """
    out: List[str] = []
    i = 0
    while i < len(argv):
        word = argv[i]
        if word == "--point" and i + 1 < len(argv) and _LEADING_NUMBER.match(argv[i + 1]):
            out.append(f"--point={argv[i + 1]}")
            i += 2
            continue
        out.append(word)
        i += 1
    return out


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(join_negative_points(sys.argv[1:] if argv is None else list(argv)))
    if not args.command:
        parser.print_help()
        return 2
    try:
        return run(args)
    except RouteError as exc:
        print(f"error: {printable(str(exc))}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    except BrokenPipeError:
        # Output was piped into something that stopped reading (for example
        # head); point stdout at devnull so the final flush does not fail too.
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except (OSError, ValueError, AttributeError):
            pass
        return 0
    except Exception as exc:  # a bug, not a user mistake: one line, and never exit code 1
        detail = printable(str(exc))[:300]
        print(f"error: internal error ({type(exc).__name__}: {detail}); please report it with the input file",
              file=sys.stderr)
        return 2
