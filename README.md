# Gravel route planner

A command-line tool that checks a planned gravel or easy-trail bike route before the ride: distance and smoothed climbing, a pace model fitted to the rider's own rides, surface and difficulty screening from OpenStreetMap way tags, and a check that a routing engine has not quietly changed the route.

[![tests](https://github.com/peter-weiss-ai/gravel-route-planner/actions/workflows/tests.yml/badge.svg)](https://github.com/peter-weiss-ai/gravel-route-planner/actions/workflows/tests.yml) [![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE) ![Python 3.9 to 3.13](https://img.shields.io/badge/python-3.9%20to%203.13-blue.svg)

**Measured on synthetic routes and rides with known answers:** the pace fit recovers 5.04 minutes per flat mile (true 5.0) and 2.40 minutes per 100 ft climbed (true 2.5), each within one standard error, with a leave-one-out error of 4.4% of ride time. Smoothing cuts a noisy loop's climbing from 2,044 ft to 1,506 ft against a true 1,502 ft.

Standard library only, with no network access. It reads GPX files and BRouter-style GeoJSON, and it is not affiliated with BRouter or OpenStreetMap.

## What it does

- **Measures a route.** It reports distance and climbing from a smoothed profile, with the raw point-to-point sum shown alongside. It also gives a grade histogram, the longest sustained climb and the steepest 200 m. It says whether the route is a loop, an out-and-back, a lollipop or point-to-point.
- **Predicts moving time from the rider's own rides.** It fits `minutes = a x miles + b x (feet climbed / 100)` by least squares and prints each ride's residual, the standard errors and the leave-one-out error. It predicts moving time for any route with a typical-error band, and it warns when a route is outside the range of the rides it learned from.
- **Screens surfaces and difficulty.** It checks the way tags of every stretch (`surface`, `tracktype`, `smoothness`, `highway`, `mtb:scale`, `mtb:scale:imba`, `sac_scale`, `access`, `bicycle`) against the rider's limits and lists flagged stretches by mile. It reports the paved, gravel and trail shares, and how much of the route is untagged or only assumed.
- **Checks route integrity.** It compares a planned route with the version a router returns. It reports the length difference, the share of each route within 50 m of the other, and every stretch where one leaves the other. It also names any flagged stretch of the plan that the routed version skips.
- **Builds BRouter links.** From a route's points or from coordinates, it builds a brouter-web link for viewing and editing, and a BRouter server request whose GeoJSON answer carries the way tags.
- **Fits into scripts.** Every analysis command can print text or `--json`. Exit codes are 0 when nothing needs attention, 1 when something is flagged or differs (or most of the route has no way tags to screen), and 2 on errors.

## My part

Claude Code wrote most of the code under my direction and review. My part:

- **Caught: a loop that wasn't.** In a router's web viewer I noticed that a planned loop was not really a loop, and asked for it and every other route to be checked. The router had quietly skipped a rough section and turned the loop into an out-and-back, which is why the tool compares the shapes of the plan and the route, not their lengths, and names the stretches where they part.
- **A difficulty ceiling.** I set the rule that only easy and easy-to-intermediate trails are acceptable, so the screen's default limit is mtb:scale 1 and every stretch above it is flagged with its mile range.
- **Pace from real rides.** I specified that ride time come from recorded rides and depend on both distance and climbing, which is why the model is fitted to the rider's own rides instead of a fixed speed.
- **Tags aren't a clearance.** I decided a clean tag screen is not proof a route is rideable, so the README says to check a heatmap or recent trip reports first.

The repository contains only synthetic example data.

## Quick start

From a clone of this repository (Python 3.9 to 3.13, nothing to install):

```
python3 -m route_planner report examples/example-loop.gpx --rides examples/reference-rides.csv
python3 -m route_planner compare examples/example-loop.gpx examples/example-loop-routed.geojson
```

The example files are synthetic. They describe a made-up loop and out-and-back in the open Atlantic Ocean, near 0.2 N 0.3 E, and a set of invented rides (see [examples/README.md](examples/README.md)). Here is the output of the second command, exactly as printed:

```text
Route integrity check
  planned  examples/example-loop.gpx: 18.6 mi
  routed   examples/example-loop-routed.geojson: 18.7 mi
  length difference +0.1 mi (+0.5%; tolerance 5%)
  within 50 m of the other route: 93% of the plan, 93% of the routed version

  Parts of the plan the routed version does not follow (1)
    plan mile 6.61 to 7.91 (1.30 mi), up to 332 m away
      includes a flagged stretch of the plan, mile 7.08 to 7.64 (0.56 mi): mtb:scale=2 is above your limit of 1; smoothness=very_bad is worse than bad
  Parts of the routed version that are not in the plan (1)
    routed mile 6.61 to 8.00 (1.39 mi), up to 332 m away
  Verdict: CHECK. The routed version departs from the plan. A router can quietly go round a rough, private or closed section, so look at these stretches before riding the routed file.
```

[examples/output.txt](examples/output.txt) has the real output of `analyze`, `screen`, `fit`, `predict` and `link` on the same files. `python3 -m route_planner --help` and `<command> --help` list every option.

### Your own data

- **Routes.** Use GPX exports from a route planner or a ride recorder, with elevation in the file, since the tool does not look up elevation. GPX has no standard field for way tags. The tool reads them from a `<waytags>` element in a track point's `extensions` (format in [examples/README.md](examples/README.md)), so a plain GPX file gets distance, climbing and time but no surface screen.
- **Way tags.** A routing engine such as [BRouter](https://brouter.de/) returns them. Its GeoJSON export has a `messages` table with the OpenStreetMap tags of each stretch, and `screen` and `compare` read it directly. `link` prints a BRouter server request for this file. Open it in a browser and save the answer. The public server is shared, so for anything automated, run your own. The map data is © OpenStreetMap contributors, available under the Open Database License.
- **Reference rides.** Use a UTF-8 CSV with a `name` column, `miles` or `km`, `climb_ft` or `climb_m`, and `minutes` or `moving_time` (h:mm:ss). Lines starting with `#` are skipped. A two-part time such as `45:30` is refused, because it could mean hours or minutes, and so is a ride whose average speed falls outside 3 to 30 mph or that climbs more than 2,000 ft per mile, which usually means a unit mix-up or a typo.

With your own files in place of the `my-` names:

```
python3 -m route_planner fit my-rides.csv --save my-pace.json
python3 -m route_planner report my-route.gpx --model my-pace.json --max-mtb-scale 0
python3 -m route_planner link my-route.gpx --every-mi 1
python3 -m route_planner compare my-route.gpx my-route-routed.geojson --threshold-m 30
```

The `.gitignore` keeps GPX, GeoJSON, CSV and JSON files outside `examples/` out of the repository. A BRouter link carries the route's coordinates, so sharing a link shares the route.

## How it works

```mermaid
flowchart LR
    A["GPX or BRouter GeoJSON"] --> G["gpx.py: points, elevation, way tags per stretch"]
    G --> E["elevation.py: resample, smooth, hysteresis"]
    G --> S["surface.py: classify and check tags"]
    G --> C["compare.py: grid index, off-track stretches, shape"]
    G --> L["links.py: brouter-web and server links"]
    R["Reference rides CSV"] --> P["pace.py: least squares, leave-one-out"]
    E --> P
    E --> O["cli.py: text or JSON, exit codes"]
    S --> O
    C --> O
    P --> O
    L --> O
```

- **Elevation.** The profile is resampled every 20 m along the route and smoothed with a centred 100 m moving average. Gain and loss are then counted with a 3 m hysteresis: the profile has to reverse by at least 3 m before a new climb or descent starts, and each counted leg runs from one turning point to the next. A sustained climb is a stretch where the grade over a centred 200 m window stays at or above 2%, with breaks shorter than 200 m allowed.
- **Pace.** The two-term model has no intercept and is solved with the 2x2 normal equations. Leave-one-out residuals come from the hat matrix, `e_i / (1 - h_ii)`, so no refitting is needed. A test checks them against explicit refits. The typical-error band is the root-mean-square leave-one-out error, as a percentage of ride time.
- **Screening.** Each stretch gets one class. Paths, footways, bridleways, cycleways and steps are trail unless their surface is paved (a cycleway with no surface tag counts as paved, marked "assumed"). Otherwise the `surface` tag decides, and without one the way type does: roads count as paved and tracks as gravel, both marked "assumed". Each tag with an ordered scale (`smoothness`, `tracktype`, `sac_scale`, `mtb:scale`, `mtb:scale:imba`) is compared with the rider's limit. An `mtb:scale` range or list such as `1-2` counts at its hardest grade, and a value the tool cannot read is listed as unrecognised rather than passed. Steps (unless `--allow-steps` is given), `bicycle=no`, `bicycle=private`, `bicycle=dismount`, `access=no` or `access=private` (unless a `bicycle` tag allows bikes), sand and mud are flagged whatever the scale limits are. Adjacent stretches flagged for the same reasons are merged.
- **Integrity.** Both routes are projected to metres and sampled every 10 m. A grid index over each route's segments gives the distance from every sample to the other route. When the other route is beyond the 2 km search radius, the search goes a little further to prove how far away it is at least, so the next samples are known to be beyond 2 km without searching again. The result is the same as searching at every sample. Runs of samples farther than the threshold, if longer than 100 m, are reported in both directions.
- **Shape.** A sample counts as retraced if another part of the route passes within 30 m in the opposite direction, at least 300 m away along the route. A route is closed when its start and end are within 200 m of each other and within a fifth of its length, so a short straight track is not mistaken for a loop. A route with 75% or more retraced is an out-and-back. A closed route with 15% or less is a loop, and a closed route in between is a lollipop. Anything else is point-to-point.

## Design decisions

- **Smooth, then count with hysteresis, instead of summing every rise.** Point-to-point sums count noise as climbing: on the noisy example loop they give 2,044 ft against a true 1,502 ft. The smoothed count gives 1,506 ft. The trade-off is that real rollers under 3 m are ignored, and the steepest-grade figures are slightly softened.
- **A two-term linear pace model.** Each coefficient means something (minutes per flat mile, minutes per 100 ft), a dozen rides are enough to fit it, and leave-one-out error has a closed form. The trade-off is that it ignores surface, stops, wind and fatigue, and it treats a steep wall like a gentle drag with the same climbing.
- **Report what the tags say, and say what is missing.** Untagged distance is reported as unknown, never as fine, and inferred classes are labelled "assumed". The trade-off is that a sparsely tagged route gets a weak screen, and the output says so.
- **Compare the shapes, not the lengths.** In the example, the routed version is only 0.5% longer, yet it leaves the plan for 1.30 mi and skips the flagged stretch. A length check alone would pass it. The trade-off is that two parallel roads closer than the threshold (50 m by default) look like the same road.
- **Standard library only, and no network.** The tool runs on Python 3.9 to 3.13 with nothing to install, and it never sends a route anywhere. The trade-off is that it has no map view and no elevation lookup, and BRouter output has to be fetched by hand.
- **Synthetic examples generated in code.** The examples and tests show no real route. The generator also knows the truth (the noise-free profile and the pace coefficients), so the tests can check results against it. The trade-off is that the examples are tidier than real data: smooth profiles, evenly spread rides and complete tags do not show the gaps, spikes and sparse tagging of real recorded tracks.

## How I know it works

`python3 -m unittest discover -s tests -v` runs 143 tests. They pass on Python 3.9 and 3.13, and CI runs them on 3.10 and 3.13. They cover:

- **Parsing.** GPX 1.0 and 1.1, with or without a namespace, in UTF-8 or UTF-16, routes and tracks, way tags carried forward, and BRouter-style messages matched by coordinates and, as a fallback, by distance. Hostile or broken input is refused with a clear error: XML entity bombs in UTF-8 and UTF-16 (which a byte search cannot see), any DTD, GPS glitches, over-long routes, deeply nested JSON, integers too large for floating point, devices and named pipes. Implausible elevations are dropped and counted.
- **Elevation.** Hysteresis on known profiles, including a small dip before the first climb, the noise rejection on the example loop (within 2% of the true climb), climb detection with short and long breaks, and grade bins.
- **Pace.** Exact recovery on noise-free rides, leave-one-out residuals checked against explicit refits, refusal of fits that cannot separate distance from climbing, and CSV errors that name the row. Ambiguous times, decimal commas, unit mix-ups, absurd climbing, non-UTF-8 and binary files are refused, numbers too large to fit give an error instead of NaN, model files with NaN, infinite or impossible values are rejected, and model files are written atomically with no NaN anywhere in them.
- **Screening.** Every limit rule, including access tags and `mtb:scale` ranges, the class table, merging of flagged stretches and the expected flags on both examples.
- **Comparison and shape.** The grid search checked against brute force on random points, for short and for long segments, a 1,000 km segment indexed in fewer than 50,000 grid cells (its bounding box holds 50 million), the skip past far samples checked against searching every sample (also with a threshold above 2 km), two 200 km routes 3 km apart compared in under five seconds, a known detour located to within 15 m, length tolerance, and loop, out-and-back, lollipop and point-to-point shapes, including a short straight track that is not a loop.
- **CLI.** Every command in `examples/output.txt` is run again, and its output and exit code must match. Regenerated example files must match the committed ones byte for byte, and `demo-files` never overwrites a file without `--force`. User mistakes, absurd numbers in input files, and even internal errors must give one-line errors with no traceback, and control characters in names or tags from a file are never printed to the terminal.

Measured on the examples, with the command that reproduces each number:

| What | Result | Command |
| --- | --- | --- |
| Climbing of the noisy loop (true 1,502 ft) | raw 2,044 ft, smoothed 1,506 ft | `analyze examples/example-loop.gpx` |
| Climbing of the noisy out-and-back (true 669 ft) | raw 1,088 ft, smoothed 664 ft | `analyze examples/example-out-and-back.gpx` |
| Pace fit on 12 invented rides (true a = 5.0, b = 2.5) | a = 5.04 (standard error 0.16), b = 2.40 (standard error 0.25) | `fit examples/reference-rides.csv` |
| Leave-one-out error of that fit | RMSE 6.9 min; RMS relative error 4.4% | `fit examples/reference-rides.csv` |

Each command is run as `python3 -m route_planner <command>`. The true climbing figures come from the noise-free profiles and are printed by `python3 -m route_planner demo-files <folder>`, which writes the example files into a new or empty folder (it overwrites files of the same names only with `--force`).

## Limits

- **Way tags can be missing, out of date or wrong**, and difficulty scales such as `mtb:scale` are one mapper's judgement. A clean screen means only that nothing in the tags was above the limits. BRouter's data keeps only the tags in its own lookup table, so a tag it drops cannot be screened. Check a ride heatmap, recent trip reports or local knowledge before riding an unfamiliar stretch.
- **The pace model predicts moving time only.** It does not include stops, weather, surface, group pace or fatigue on long days. Climbing in the reference rides should be measured the same way as the route's climbing. Running past rides' GPX files through `analyze` is the most consistent option, since bike computers and map services count climbing differently. Fewer than six rides gives a rough error estimate, and the band is a typical error, not a confidence interval.
- **Elevation comes from the file.** Planned routes take it from a terrain model and recorded rides from GPS or a barometer, and the two can disagree by more than the smoothing removes.
- **The comparison is geometric.** Roads closer together than the threshold are not told apart, stretches shorter than 100 m are ignored, and distances beyond 2 km are reported as "more than 2 km". Every pass over the same ground is checked, so a route that repeats a short circuit many times is slow to compare: 150 laps of a 1 km circuit can take ten seconds or more.
- **The shape thresholds are heuristics** (a gap between start and end of up to 200 m, and no more than a fifth of the length, counts as closed, with a 30 m retrace radius). Laps ridden twice in the same direction are not detected.
- **The links follow the brouter-web and BRouter server URL formats as documented in their source.** The tests check the text they build, not the live sites.
- **Inputs have hard limits.** Files are read up to 50 MB and routes up to 1,000 km. A jump of more than 50 km between two consecutive points is refused as a GPS glitch, and the stray point has to be removed by hand. Elevations outside -500 to 9,000 m are treated as missing.
- **Distances assume a spherical Earth.** A jittery recorded track reads slightly long, while planned routes are not affected. Output is in miles and feet, with kilometres for the total distance.

## Where to look first

- [route_planner/elevation.py](route_planner/elevation.py): resampling, the hysteresis filter and climb detection.
- [route_planner/pace.py](route_planner/pace.py): the least-squares fit with closed-form leave-one-out errors.
- [route_planner/compare.py](route_planner/compare.py): the grid index, off-track stretches and route shape.
- [route_planner/surface.py](route_planner/surface.py): surface classes and the limit rules.
- [route_planner/synthetic.py](route_planner/synthetic.py): how the example routes and rides are generated, and what the truth is.
- [tests/test_cli.py](tests/test_cli.py): re-runs every recorded example command.

## License

MIT, see [LICENSE](LICENSE).
