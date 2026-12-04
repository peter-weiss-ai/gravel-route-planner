"""Surface mix and difficulty screening from OpenStreetMap way tags.

Each stretch of the route is put in one surface class (paved, gravel, trail
or unknown) and checked against the rider's limits. The tags are only as good
as the map: they can be missing, out of date or wrong.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .geo import RouteError
from .gpx import Route, Tags

PAVED = {
    "asphalt", "paved", "concrete", "concrete:plates", "concrete:lanes", "paving_stones",
    "sett", "cobblestone", "unhewn_cobblestone", "chipseal", "metal", "wood", "bricks",
}
UNPAVED = {
    "gravel", "fine_gravel", "compacted", "unpaved", "dirt", "earth", "ground", "grass",
    "pebblestone", "sand", "mud", "rock", "woodchips", "grass_paver", "shells",
}
PATH_LIKE = {"path", "footway", "bridleway", "cycleway", "steps"}
ROADS = {
    "motorway", "trunk", "primary", "secondary", "tertiary", "unclassified", "residential",
    "living_street", "service", "motorway_link", "trunk_link", "primary_link",
    "secondary_link", "tertiary_link", "road",
}
SOFT_SURFACES = {"sand", "mud"}
CLOSED_ACCESS = {"no", "private"}  # access values that close a way to the public
BIKES_ALLOWED = {"yes", "designated", "permissive"}  # bicycle values that override them
BICYCLE_REASONS = {
    "no": "bicycle=no (bikes not allowed)",
    "private": "bicycle=private (bikes only with the owner's permission)",
    "dismount": "bicycle=dismount (walk the bike)",
}

SMOOTHNESS = ["excellent", "good", "intermediate", "bad", "very_bad", "horrible", "very_horrible", "impassable"]
TRACKTYPE = ["grade1", "grade2", "grade3", "grade4", "grade5"]
SAC_SCALE = [
    "hiking", "mountain_hiking", "demanding_mountain_hiking", "alpine_hiking",
    "demanding_alpine_hiking", "difficult_alpine_hiking",
]
CLASSES = ("paved", "gravel", "trail", "unknown")
# Above this share of untagged distance the screen cannot vouch for the route.
UNSCREENED_SHARE = 0.5


@dataclass
class Limits:
    """The hardest conditions the rider accepts. Defaults suit a gravel bike
    on easy-to-intermediate trails."""

    max_mtb_scale: float = 1.0
    max_mtb_imba: int = 1
    worst_smoothness: str = "bad"
    worst_tracktype: str = "grade4"
    worst_sac_scale: str = "hiking"
    allow_steps: bool = False

    def describe(self) -> str:
        parts = [
            f"mtb:scale up to {_fmt_scale(self.max_mtb_scale)}",
            f"mtb:scale:imba up to {self.max_mtb_imba}",
            f"smoothness no worse than {self.worst_smoothness}",
            f"tracktype up to {self.worst_tracktype}",
            f"sac_scale up to {self.worst_sac_scale}",
            "steps allowed" if self.allow_steps else "no steps",
            "no access=no/private",
            "no bicycle=no/private/dismount",
            "no sand or mud",
        ]
        return ", ".join(parts)

    def validate(self) -> None:
        if self.worst_smoothness not in SMOOTHNESS:
            raise RouteError(f"smoothness must be one of: {', '.join(SMOOTHNESS)}")
        if self.worst_tracktype not in TRACKTYPE:
            raise RouteError(f"tracktype must be one of: {', '.join(TRACKTYPE)}")
        if self.worst_sac_scale not in SAC_SCALE:
            raise RouteError(f"sac_scale must be one of: {', '.join(SAC_SCALE)}")
        if not (math.isfinite(self.max_mtb_scale) and 0 <= self.max_mtb_scale <= 6):
            raise RouteError("the mtb:scale limit must be between 0 and 6")
        if not 0 <= self.max_mtb_imba <= 4:
            raise RouteError("the mtb:scale:imba limit must be between 0 and 4")


def _fmt_scale(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else f"{x:g}"


_GRADE = r"([0-6])\s*([+-]?)"
_ONE_GRADE = re.compile(rf"^\s*{_GRADE}\s*$")
_GRADE_RANGE = re.compile(rf"^\s*{_GRADE}\s*-\s*{_GRADE}\s*$")


def _grade_value(digit: str, sign: str) -> float:
    return float(digit) + (0.5 if sign == "+" else -0.5 if sign == "-" else 0.0)


def parse_mtb_scale(value: str) -> Optional[float]:
    """Read an ``mtb:scale`` value; None if it is not one this tool understands.

    ``"2"`` -> 2.0, ``"1+"`` -> 1.5 and ``"1-"`` -> 0.5. A range (``"1-2"``)
    or a list (``"1;2"``) gives its hardest grade, so a stretch is never
    passed on its easiest reading. Anything else, such as ``"2 or 3"`` or
    ``"7"``, is unreadable and gets reported as unrecognized, not as fine.
    """
    parts = re.split(r"[;,/]", value or "")
    grades: List[float] = []
    for part in parts:
        m = _ONE_GRADE.match(part)
        if m:
            grades.append(_grade_value(m.group(1), m.group(2)))
            continue
        m = _GRADE_RANGE.match(part)
        if m:
            grades.append(max(_grade_value(m.group(1), m.group(2)), _grade_value(m.group(3), m.group(4))))
            continue
        return None
    return max(grades) if grades else None


def classify(tags: Optional[Tags]) -> Tuple[str, bool]:
    """Surface class and whether it was assumed (no surface tag)."""
    if not tags:
        return "unknown", False
    highway = tags.get("highway", "")
    surface = tags.get("surface", "").split(";")[0]
    if highway in PATH_LIKE:
        if surface in PAVED:
            return "paved", False
        if highway == "cycleway" and not surface:
            return "paved", True
        return "trail", not surface
    if surface in PAVED:
        return "paved", False
    if surface in UNPAVED:
        return "gravel", False
    if highway == "track":
        if tags.get("tracktype") == "grade1":
            return "paved", True
        return "gravel", True
    if highway in ROADS:
        return "paved", True
    return "unknown", False


def check(tags: Optional[Tags], limits: Limits) -> List[str]:
    """Reasons this stretch is above the rider's limits (empty if fine)."""
    if not tags:
        return []
    reasons = []
    raw = tags.get("mtb:scale")
    if raw is not None:
        scale = parse_mtb_scale(raw)
        if scale is not None and scale > limits.max_mtb_scale:
            reasons.append(f"mtb:scale={raw} is above your limit of {_fmt_scale(limits.max_mtb_scale)}")
    raw = tags.get("mtb:scale:imba")
    if raw is not None:
        scale = parse_mtb_scale(raw)
        if scale is not None and scale > limits.max_mtb_imba:
            reasons.append(f"mtb:scale:imba={raw} is above your limit of {limits.max_mtb_imba}")
    reasons += _ordered(tags, "smoothness", SMOOTHNESS, limits.worst_smoothness, "is worse than")
    reasons += _ordered(tags, "tracktype", TRACKTYPE, limits.worst_tracktype, "is rougher than")
    reasons += _ordered(tags, "sac_scale", SAC_SCALE, limits.worst_sac_scale, "is harder than")
    if tags.get("highway") == "steps" and not limits.allow_steps:
        reasons.append("highway=steps (carry the bike)")
    bicycle = tags.get("bicycle", "")
    access = tags.get("access", "")
    if bicycle in BICYCLE_REASONS:
        reasons.append(BICYCLE_REASONS[bicycle])
    elif access in CLOSED_ACCESS and bicycle not in BIKES_ALLOWED:
        reasons.append(f"access={access} (no public access)")
    surface = tags.get("surface", "").split(";")[0]
    if surface in SOFT_SURFACES:
        reasons.append(f"surface={surface} (soft, often not rideable)")
    return reasons


def _ordered(tags: Tags, key: str, scale: Sequence[str], worst: str, verb: str) -> List[str]:
    value = tags.get(key)
    if value is None or value not in scale:
        return []
    if scale.index(value) > scale.index(worst):
        return [f"{key}={value} {verb} {worst}"]
    return []


@dataclass
class Stretch:
    start_m: float
    end_m: float
    reasons: List[str]
    tags: Dict[str, str]

    @property
    def length_m(self) -> float:
        return self.end_m - self.start_m


@dataclass
class ScreenResult:
    total_m: float
    class_m: Dict[str, float]
    assumed_m: Dict[str, float]
    untagged_m: float
    flagged: List[Stretch]
    unrecognized: List[str] = field(default_factory=list)

    @property
    def flagged_m(self) -> float:
        return sum(s.length_m for s in self.flagged)


def screen(route: Route, limits: Optional[Limits] = None) -> ScreenResult:
    limits = limits or Limits()
    limits.validate()
    cum = route.cumulative_m()
    class_m = {c: 0.0 for c in CLASSES}
    assumed_m = {c: 0.0 for c in CLASSES}
    untagged = 0.0
    flagged: List[Stretch] = []
    unrecognized = set()
    # Many stretches share one tags dict (a way is split into many segments),
    # so each distinct dict is classified and checked once.
    seen: Dict[int, Tuple[str, bool, List[str]]] = {}
    for i, tags in enumerate(route.seg_tags):
        a, b = cum[i], cum[i + 1]
        length = b - a
        if not tags:
            cls, assumed = classify(tags)
            class_m[cls] += length
            if assumed:
                assumed_m[cls] += length
            untagged += length
            continue
        known = seen.get(id(tags))
        if known is None:
            for key, scale in (("smoothness", SMOOTHNESS), ("tracktype", TRACKTYPE), ("sac_scale", SAC_SCALE)):
                if key in tags and tags[key] not in scale:
                    unrecognized.add(f"{key}={tags[key]}")
            for key in ("mtb:scale", "mtb:scale:imba"):
                if key in tags and parse_mtb_scale(tags[key]) is None:
                    unrecognized.add(f"{key}={tags[key]}")
            known = seen[id(tags)] = classify(tags) + (check(tags, limits),)
        cls, assumed, reasons = known
        class_m[cls] += length
        if assumed:
            assumed_m[cls] += length
        if not reasons:
            continue
        last = flagged[-1] if flagged else None
        if last is not None and abs(last.end_m - a) < 1e-6 and last.reasons == reasons and (last.tags is tags or last.tags == tags):
            last.end_m = b
        else:
            flagged.append(Stretch(a, b, list(reasons), tags))  # tags shared, not copied: nothing changes them
    return ScreenResult(cum[-1], class_m, assumed_m, untagged, flagged, sorted(unrecognized))
