"""Personal pace model fitted from the rider's own reference rides.

The model has no intercept and two terms:

    minutes = a * miles + b * (feet climbed / 100)

``a`` is the time per mile on flat ground and ``b`` the extra time per 100 ft
of climbing. It is fitted by ordinary least squares on the reference rides.
Leave-one-out errors come from the hat matrix, so no refitting loop is needed.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
from dataclasses import asdict, dataclass, field
from typing import List, Optional

from .fileio import atomic_write_text, load_json, read_input_bytes
from .geo import RouteError

MODEL_VERSION = 1
MIN_RIDES = 3
KM_PER_MILE = 1.609344
FT_PER_M = 1 / 0.3048
MAX_CSV_BYTES = 5 * 1024 * 1024
MAX_MODEL_BYTES = 5 * 1024 * 1024
# Average moving speeds outside this range are treated as a unit mistake
# (for example minutes:seconds typed where hours:minutes:seconds was meant).
MIN_MPH = 3.0
MAX_MPH = 30.0
# More climbing per mile than this (a 38% average grade) is a unit mistake or a
# typo, and absurd values would overflow the fit.
MAX_FT_PER_MILE = 2000.0
# Above this typical error the model is too rough to plan with.
ROUGH_MODEL_PCT = 25.0
_THOUSANDS = re.compile(r"^[+-]?\d{1,3}(,\d{3})+(\.\d+)?$")


@dataclass
class Ride:
    name: str
    miles: float
    climb_ft: float
    minutes: float


@dataclass
class PaceModel:
    a_min_per_mile: float
    b_min_per_100ft: float
    n_rides: int
    rmse_min: float
    loo_rmse_min: float
    loo_rms_pct: float
    se_a: Optional[float]
    se_b: Optional[float]
    miles_range: List[float]
    ft_per_mile_range: List[float]
    residuals: List[dict] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def predict_minutes(self, miles: float, climb_ft: float) -> float:
        return self.a_min_per_mile * miles + self.b_min_per_100ft * climb_ft / 100.0

    def to_json(self) -> dict:
        d = _json_safe(asdict(self))
        d["model"] = "minutes = a * miles + b * (feet climbed / 100)"
        d["version"] = MODEL_VERSION
        return d


def _json_safe(value):
    """``value`` with every NaN or infinity, however deeply nested, replaced by None."""
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


class AmbiguousDuration(ValueError):
    """A two-part time such as ``45:30``: hours:minutes or minutes:seconds?"""


def parse_duration(text: str) -> float:
    """Minutes from ``h:mm:ss``.

    A two-part value such as ``45:30`` raises AmbiguousDuration, because
    spreadsheets write both hours:minutes and minutes:seconds that way.
    """
    parts = text.strip().split(":")
    if not all(p.strip().isdigit() for p in parts):
        raise ValueError(text)
    if len(parts) == 2:
        raise AmbiguousDuration(text)
    if len(parts) != 3:
        raise ValueError(text)
    hours, mins, secs = (int(p) for p in parts)
    if mins >= 60 or secs >= 60:
        raise ValueError(text)
    return hours * 60 + mins + secs / 60.0


def load_rides(path: str) -> List[Ride]:
    """Read reference rides from CSV.

    Columns (header names are case-insensitive): ``name`` (optional), a
    distance column ``miles`` or ``km``, a climbing column ``climb_ft`` or
    ``climb_m``, and a time column ``minutes`` or ``moving_time`` (h:mm:ss).
    Lines starting with ``#`` are ignored.
    """
    data = read_input_bytes(path, MAX_CSV_BYTES)
    if b"\x00" in data:
        raise RouteError(
            f"{path}: this looks like a binary file, not a CSV; binary ride files such as .fit "
            "are not supported, so export a CSV with one row per ride"
        )
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise RouteError(
            f"{path}: not a UTF-8 text CSV (re-save it as 'CSV UTF-8'); binary ride files such as "
            ".fit are not supported"
        ) from None
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    if not lines:
        raise RouteError(f"{path}: no rides found")
    try:
        return _rides_from_lines(lines, path)
    except csv.Error as exc:
        raise RouteError(f"{path}: not a readable CSV ({exc})") from None


def _rides_from_lines(lines: List[str], path: str) -> List[Ride]:
    reader = csv.DictReader(io.StringIO("\n".join(lines)))
    fields = {(f or "").strip().lower(): f for f in (reader.fieldnames or [])}

    def col(*names: str) -> Optional[str]:
        for n in names:
            if n in fields:
                return fields[n]
        return None

    c_name = col("name", "ride")
    c_mi, c_km = col("miles"), col("km")
    c_ft, c_m = col("climb_ft", "feet"), col("climb_m")
    c_min, c_time = col("minutes"), col("moving_time")
    missing = []
    if not (c_mi or c_km):
        missing.append("miles or km")
    if not (c_ft or c_m):
        missing.append("climb_ft or climb_m")
    if not (c_min or c_time):
        missing.append("minutes or moving_time")
    if missing:
        raise RouteError(f"{path}: missing column(s): {', '.join(missing)}")

    rides = []
    for row_no, row in enumerate(reader, start=2):
        label = (row.get(c_name) or "").strip() if c_name else ""
        label = label or f"ride {len(rides) + 1}"
        where = f"{path}: data row {row_no - 1} ({label})"
        try:
            dist = _number(row, c_mi) if c_mi else _number(row, c_km) / KM_PER_MILE
            climb = _number(row, c_ft) if c_ft else _number(row, c_m) * FT_PER_M
            if c_min:
                minutes = _number(row, c_min)
            else:
                minutes = parse_duration(row.get(c_time) or "")
        except AmbiguousDuration as exc:
            raise RouteError(
                f"{where}: moving_time {str(exc)!r} could be hours:minutes or minutes:seconds; "
                "write it as h:mm:ss (for example 0:45:30)"
            ) from None
        except ValueError:
            raise RouteError(f"{where} has a missing or non-numeric value") from None
        if dist <= 0 or climb < 0 or minutes <= 0:
            raise RouteError(f"{where} needs distance > 0, climbing >= 0 and time > 0")
        mph = dist / (minutes / 60.0)
        if not MIN_MPH <= mph <= MAX_MPH:
            raise RouteError(
                f"{where}: {dist:.1f} mi in {format_minutes(minutes)} is {mph:.1f} mph on average, "
                f"outside {MIN_MPH:g} to {MAX_MPH:g} mph; check the units of the distance and time columns"
            )
        if climb / dist > MAX_FT_PER_MILE:
            raise RouteError(
                f"{where}: {climb:,.6g} ft of climbing in {dist:.1f} mi is more than {MAX_FT_PER_MILE:,.0f} ft "
                "per mile; check the climbing column and its units"
            )
        rides.append(Ride(label, dist, climb, minutes))
    if not rides:
        raise RouteError(f"{path}: no rides found")
    return rides


def _number(row: dict, column: Optional[str]) -> float:
    """A number from a CSV cell. Commas are accepted only as thousands
    separators (``1,450``); a decimal comma such as ``12,5`` is refused rather
    than read as 125."""
    value = (row.get(column) or "").strip() if column else ""
    if "," in value:
        if not _THOUSANDS.match(value):
            raise ValueError(value)
        value = value.replace(",", "")
    x = float(value)
    if not math.isfinite(x):
        raise ValueError(value)
    return x


_TOO_LARGE = (
    "the reference rides hold numbers too large to fit; check the distance, climbing and time columns"
)


def fit(rides: List[Ride]) -> PaceModel:
    """Least-squares fit of minutes = a * miles + b * (feet / 100).

    Raises RouteError rather than return NaN or infinite coefficients when
    the numbers are too large for floating point.
    """
    n = len(rides)
    if n < MIN_RIDES:
        raise RouteError(f"need at least {MIN_RIDES} reference rides to fit two terms and see the error; got {n}")
    x1 = [r.miles for r in rides]
    x2 = [r.climb_ft / 100.0 for r in rides]
    y = [r.minutes for r in rides]
    s11 = sum(v * v for v in x1)
    s22 = sum(v * v for v in x2)
    s12 = sum(u * v for u, v in zip(x1, x2))
    s1y = sum(u * v for u, v in zip(x1, y))
    s2y = sum(u * v for u, v in zip(x2, y))
    if not all(math.isfinite(v) for v in (s11, s22, s12, s1y, s2y, s11 * s22, s12 * s12)):
        raise RouteError(_TOO_LARGE)
    if s22 == 0:
        raise RouteError("none of the reference rides has any climbing, so the climbing term cannot be fitted")
    if s12 * s12 / (s11 * s22) > 0.9995:
        raise RouteError(
            "the reference rides all have about the same feet climbed per mile, so distance and "
            "climbing cannot be separated; add some flatter and some hillier rides"
        )
    det = s11 * s22 - s12 * s12
    inv11, inv22, inv12 = s22 / det, s11 / det, -s12 / det
    a = inv11 * s1y + inv12 * s2y
    b = inv12 * s1y + inv22 * s2y
    if not all(math.isfinite(v) for v in (det, a, b)) or det <= 0:
        raise RouteError(_TOO_LARGE)

    residuals = []
    sq = loo_sq = loo_pct_sq = 0.0
    n_loo = 0
    for r, u, v, t in zip(rides, x1, x2, y):
        pred = a * u + b * v
        e = t - pred
        h = u * u * inv11 + 2 * u * v * inv12 + v * v * inv22
        # A ride with leverage close to 1 decides the fit on its own, so its
        # leave-one-out error is undefined; it is left out of the LOO figures.
        loo_e = e / (1.0 - h) if h < 1.0 - 1e-6 else None
        sq += e * e
        if loo_e is not None:
            n_loo += 1
            loo_sq += loo_e * loo_e
            rel = loo_e / t
            loo_pct_sq += rel * rel  # not ** 2, which raises OverflowError instead of giving inf
        residuals.append(
            {
                "name": r.name,
                "miles": r.miles,
                "climb_ft": r.climb_ft,
                "minutes": t,
                "predicted": pred,
                "residual": e,
                "residual_pct": 100.0 * e / t,
                "loo_residual": loo_e,
            }
        )
    if not (math.isfinite(sq) and math.isfinite(loo_sq) and math.isfinite(loo_pct_sq)):
        raise RouteError(_TOO_LARGE)
    se_a = se_b = None
    if n > 2:
        sigma2 = sq / (n - 2)
        se_a, se_b = math.sqrt(sigma2 * inv11), math.sqrt(sigma2 * inv22)

    warnings = []
    if a <= 0:
        warnings.append("the per-mile term is not positive, which is not physical; check the reference rides")
    if b < 0:
        warnings.append(
            "the climbing term is negative, which is not physical; the rides probably differ in other "
            "ways (surface, stops, effort), so add more rides or check the climbing figures"
        )
    if n < 6:
        warnings.append(f"only {n} reference rides; the error estimates are rough")
    loo_rms_pct = 100.0 * math.sqrt(loo_pct_sq / n_loo) if n_loo else math.nan
    if math.isfinite(loo_rms_pct) and loo_rms_pct > ROUGH_MODEL_PCT:
        warnings.append(
            f"the typical error is {loo_rms_pct:.0f}% of ride time, so the model is too rough to plan "
            "with; check the reference rides for mistakes or mixed kinds of riding"
        )
    ft_per_mile = [r.climb_ft / r.miles for r in rides]
    return PaceModel(
        a_min_per_mile=a,
        b_min_per_100ft=b,
        n_rides=n,
        rmse_min=math.sqrt(sq / n),
        loo_rmse_min=math.sqrt(loo_sq / n_loo) if n_loo else math.nan,
        loo_rms_pct=loo_rms_pct,
        se_a=se_a,
        se_b=se_b,
        miles_range=[min(x1), max(x1)],
        ft_per_mile_range=[min(ft_per_mile), max(ft_per_mile)],
        residuals=residuals,
        warnings=warnings,
    )


@dataclass
class Prediction:
    minutes: float
    low_minutes: float
    high_minutes: float
    warnings: List[str]


def predict(model: PaceModel, miles: float, climb_ft: float) -> Prediction:
    """Predicted moving time with a typical-error band and range warnings."""
    minutes = model.predict_minutes(miles, climb_ft)
    pct = model.loo_rms_pct / 100.0 if math.isfinite(model.loo_rms_pct) else 0.0
    warnings = []
    lo, hi = model.miles_range
    if miles < lo * 0.9 or miles > hi * 1.1:
        warnings.append(
            f"{miles:.1f} mi is outside the {lo:.1f} to {hi:.1f} mi range of the reference rides"
        )
    fpm = climb_ft / miles if miles > 0 else 0.0
    flo, fhi = model.ft_per_mile_range
    if fpm < flo * 0.9 - 1 or fpm > fhi * 1.1 + 1:
        warnings.append(
            f"{fpm:.0f} ft climbed per mile is outside the {flo:.0f} to {fhi:.0f} ft/mi range of the reference rides"
        )
    if minutes <= 0:
        warnings.append("the model predicts no time for this route, which is not physical; refit it")
    if pct * 100.0 > ROUGH_MODEL_PCT:
        warnings.append(
            f"the model's typical error is {pct * 100.0:.0f}% of ride time, too rough to plan with; "
            "refit it with more or cleaner reference rides"
        )
    low = max(0.0, minutes * (1 - pct))
    high = max(0.0, minutes * (1 + pct))
    return Prediction(minutes, low, high, warnings)


def save_model(model: PaceModel, path: str) -> None:
    """Write the model as JSON atomically (temp file, then rename)."""
    data = json.dumps(model.to_json(), indent=2, allow_nan=False) + "\n"
    try:
        atomic_write_text(path, data)
    except OSError as exc:
        raise RouteError(f"cannot write {path}: {exc.strerror or exc}") from None


def _reject_constant(name: str):
    raise ValueError(f"{name} is not allowed in a model file")


def load_model(path: str) -> PaceModel:
    """Read a model written by save_model, refusing anything incomplete or not finite."""
    data = read_input_bytes(path, MAX_MODEL_BYTES)
    try:
        raw = load_json(data.decode("utf-8-sig"), parse_constant=_reject_constant)
    except RecursionError:
        raise RouteError(f"{path}: not valid JSON (nested too deeply)") from None
    except ValueError as exc:  # includes UnicodeDecodeError
        raise RouteError(f"{path}: not valid JSON ({exc})") from None
    if not isinstance(raw, dict) or raw.get("version") != MODEL_VERSION:
        raise RouteError(f"{path}: not a pace model file written by this tool")
    damaged = RouteError(f"{path}: the pace model file is incomplete or damaged")
    try:
        model = PaceModel(
            a_min_per_mile=_finite(raw["a_min_per_mile"]),
            b_min_per_100ft=_finite(raw["b_min_per_100ft"]),
            n_rides=int(raw["n_rides"]),
            rmse_min=_finite(raw["rmse_min"], minimum=0.0),
            loo_rmse_min=_finite_or_nan(raw["loo_rmse_min"]),
            loo_rms_pct=_finite_or_nan(raw["loo_rms_pct"]),
            se_a=None if raw.get("se_a") is None else _finite(raw["se_a"], minimum=0.0),
            se_b=None if raw.get("se_b") is None else _finite(raw["se_b"], minimum=0.0),
            miles_range=[_finite(v) for v in raw["miles_range"]],
            ft_per_mile_range=[_finite(v) for v in raw["ft_per_mile_range"]],
            residuals=list(raw.get("residuals") or []),
            warnings=[str(w) for w in raw.get("warnings") or []],
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        raise damaged from None
    if len(model.miles_range) != 2 or len(model.ft_per_mile_range) != 2 or model.n_rides < MIN_RIDES:
        raise damaged
    if model.miles_range[0] > model.miles_range[1] or model.ft_per_mile_range[0] > model.ft_per_mile_range[1]:
        raise damaged
    return model


def _finite(value, minimum: Optional[float] = None) -> float:
    """A finite float (bools and non-numbers refused), optionally at least ``minimum``."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise TypeError(value)
    x = float(value)
    if not math.isfinite(x) or (minimum is not None and x < minimum):
        raise ValueError(value)
    return x


def _finite_or_nan(value) -> float:
    """None (saved for an undefined figure) becomes NaN; anything else must be finite and >= 0."""
    return math.nan if value is None else _finite(value, minimum=0.0)


def format_minutes(minutes: float) -> str:
    """``95.4`` -> ``"1 h 35 min"``; negative values keep their sign (``"-2 h 59 min"``)."""
    if not math.isfinite(minutes):
        raise ValueError(f"cannot format {minutes!r} minutes")
    total = int(round(abs(minutes)))
    sign = "-" if minutes < 0 and total else ""
    h, m = divmod(total, 60)
    return f"{sign}{h} h {m:02d} min" if h else f"{sign}{m} min"
