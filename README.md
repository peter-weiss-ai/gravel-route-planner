# Gravel route planner

A command-line tool that finds gravel, road and trail rides around a start point, then checks each one before the ride: distance and climbing with elevation noise smoothed out, a pace model fitted to the rider's own rides, surface and difficulty screening from the OpenStreetMap tags on each road and trail (way tags, such as `surface=gravel`), and a check that a routing engine has not quietly changed the route.

[![tests](https://github.com/peter-weiss-ai/gravel-route-planner/actions/workflows/tests.yml/badge.svg)](https://github.com/peter-weiss-ai/gravel-route-planner/actions/workflows/tests.yml) [![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE) ![Python 3.9 to 3.13](https://img.shields.io/badge/python-3.9%20to%203.13-blue.svg)

![The top five gravel loops of about 30 miles that find returned for one start point in Emporia, Kansas, drawn on an OpenStreetMap map, one color per ride, with each ride's distance, gravel share and climbing](docs/images/find.png)

**[See a search, the map and the charts →](docs/DEMO.md)**

**Measured on synthetic routes and rides with known answers:** the pace fit recovers 5.04 minutes per flat mile (true 5.0) and 2.40 minutes per 100 ft climbed (true 2.5), each within one standard error, and when each ride is predicted from a fit to the other rides (leave-one-out), the typical miss is 4.4% of ride time. Smoothing cuts a noisy loop's climbing from 2,044 ft to 1,506 ft against a true 1,502 ft; without it, the noise on every elevation point counts as climbing.

Standard library only. It reads GPX files (the usual route file format) and BRouter-style GeoJSON. Only `find` uses the network: each request carries the waypoints it builds, the profile name and the tool's name and version to a BRouter server, and nothing else leaves the computer.

## What it does

- **Finds rides around a start point.** Give it a start, a length and a kind of ride (gravel, road, trail or mixed), as a loop or an out-and-back. It asks a [BRouter](https://brouter.de/) server for a ride in each of up to 16 directions, measures and screens every answer with the checks below, drops repeats and ranks the rest. Each ride comes with a brouter-web link and, if asked, a GPX file with its way tags.
- **Measures a route.** It reports distance and climbing from a smoothed profile, with the raw point-to-point sum shown alongside. It also gives a grade histogram, the longest sustained climb and the steepest 200 m. It says whether the route is a loop, an out-and-back, a lollipop or point-to-point.
- **Predicts moving time from the rider's own rides.** It fits `minutes = a x miles + b x (feet climbed / 100)` by least squares, prints each ride's residual, the standard errors and the leave-one-out error, and predicts moving time for any route with a typical-error band, warning when a route is outside the range of the rides it learned from.
- **Screens surfaces and difficulty.** It checks the way tags of every stretch (`surface`, `tracktype`, `smoothness`, `highway`, `mtb:scale`, `mtb:scale:imba`, `sac_scale`, `access`, `bicycle`) against the rider's limits and lists flagged stretches by mile. It reports the paved, gravel and trail shares, and how much of the route is untagged or only assumed.
- **Checks route integrity.** It compares a planned route with the version a router returns: the length difference, the share of each route within 50 m of the other, every stretch where one leaves the other, and any flagged stretch of the plan that the routed version skips.
- **Builds BRouter links** for viewing and editing a route in brouter-web, and for a BRouter server request whose GeoJSON answer carries the way tags.
- **Fits into scripts.** Every analysis command can print text or `--json`. Exit codes are 0 when nothing needs attention, 1 when something is flagged or differs or a search stopped early, and 2 on errors.

## Quick start

From a clone of this repository (Python 3.9 to 3.13, nothing to install). Find gravel loops of about 30 miles from a start point; this one asks the public BRouter server, one request a second:

```
python3 -m route_planner find --near 38.4033,-96.1930 --miles 30 --save-dir rides
```

Check routes without the network, on the synthetic examples:

```
python3 -m route_planner report examples/example-loop.gpx --rides examples/reference-rides.csv
python3 -m route_planner compare examples/example-loop.gpx examples/example-loop-routed.geojson
```

The example files are generated in code with known true values: a loop, an out-and-back and 12 rides (see [examples/README.md](examples/README.md)). The output of `compare`, exactly as printed:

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

[examples/output.txt](examples/output.txt) has the real output of `analyze`, `screen`, `fit`, `predict`, `link` and `find --dry-run` on the same files, and [docs/DEMO.md](docs/DEMO.md) the output of a real search. `python3 -m route_planner --help` and `<command> --help` list every option.

### Your own data

- **Routes.** Use GPX exports from a route planner or a ride recorder, with elevation in the file (the tool does not look up elevation). GPX has no standard field for way tags, so the tool reads them from a `<waytags>` element in a track point's `extensions` (format in [examples/README.md](examples/README.md)); a plain GPX file gets distance, climbing and time but no surface screen.
- **Way tags.** A routing engine such as [BRouter](https://brouter.de/) returns them in the `messages` table of its GeoJSON export, which `screen` and `compare` read directly. `link` prints a BRouter server request for this file; open it in a browser and save the answer. The public server is shared, so for anything automated, run your own. The map data is © OpenStreetMap contributors, available under the Open Database License.
- **Reference rides.** Use a UTF-8 CSV with a `name` column, `miles` or `km`, `climb_ft` or `climb_m`, and `minutes` or `moving_time` (h:mm:ss). An ambiguous time such as `45:30` is refused, and so is a ride with an implausible speed or climbing rate, which usually means a unit mix-up or a typo.

With your own files in place of the `my-` names:

```
python3 -m route_planner find --near LAT,LON --miles 25 --kind gravel --model my-pace.json --save-dir rides
python3 -m route_planner fit my-rides.csv --save my-pace.json
python3 -m route_planner report my-route.gpx --model my-pace.json --max-mtb-scale 0
python3 -m route_planner link my-route.gpx --every-mi 1
python3 -m route_planner compare my-route.gpx my-route-routed.geojson --threshold-m 30
```

The `.gitignore` keeps GPX, GeoJSON, CSV and JSON files outside `examples/` out of the repository. A BRouter link carries the route's coordinates, so sharing a link shares the route.

## How it works

```mermaid
flowchart LR
    F["find: start, length, kind"] --> Q["search.py: waypoints per direction, BRouter requests"]
    Q --> G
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
    Q --> K["search.py: rank, drop repeats"]
    E --> K
    S --> K
    K --> O
```

- **Search.** For a loop, the waypoints are the corners of a square inscribed in a circle that passes through the start, with the circle's center in the chosen direction; the router visits them clockwise. An out-and-back has one turnaround point. Roads are longer than straight lines, so the square's perimeter is the target divided by a detour factor: 1.3 for the first direction, then the median of the answers so far. A direction whose answer misses the target by more than 15% is asked once more, rescaled by its own factor, unless that factor is outside 1.0 to 4.0 or the retry would leave a later direction untried under the request limit (20 by default). Two rides that each run within 50 m of the other for 80% of their length count as one. The ranking is a fixed order of rules: nothing flagged and way tags on most of the distance, then within 15% of the target length, then loops and lollipops before other shapes when a loop was asked for, then the highest share of the preferred surface (in 5% steps), then the least distance ridden twice (in 1% steps), then the closest length. Ties go clockwise from north.
- **Server answers.** `find` treats what the server sends as untrusted input. An answer is refused if it is over 5 MB, has more than 50,000 points or 50,000 way tags, is more than 4 times the target length, or does not start and end within 5 km of the start. A request gets 60 seconds for each read and 120 seconds in all. A tag is kept only if its key is shaped like an OpenStreetMap key, and tag values lose control and invisible characters before anything is printed or saved. Proxy settings are ignored and redirects are refused, so requests go only to the server named. A refused answer skips its direction. HTTP 429 or 503, a redirect, a timeout, a server that cannot be reached, three directions in a row failing the same way, or 10 minutes in all stop the search, which keeps the rides it already has. The check for repeated rides has a work limit, and the output says when it was reached. Settings and the `--save-dir` folder are checked before the first request, and ride files already in the folder are replaced only with `--force`, which also removes higher-numbered ride files left by an earlier search.
- **Elevation.** The profile is resampled every 20 m along the route and smoothed with a centered 100 m moving average. Gain and loss are then counted with a 3 m hysteresis: the profile has to reverse by at least 3 m before a new climb or descent starts, and each counted leg runs from one turning point to the next. A sustained climb is a stretch where the grade over a centered 200 m window stays at or above 2%, with breaks shorter than 200 m allowed.
- **Pace.** The two-term model has no intercept and is solved with the 2x2 normal equations. Leave-one-out residuals come from the hat matrix, `e_i / (1 - h_ii)`, so no refitting is needed. A test checks them against explicit refits. The typical-error band is the root-mean-square leave-one-out error, as a percentage of ride time.
- **Screening.** Each stretch gets one class: paths, footways, bridleways, cycleways and steps are trail unless their surface is paved; otherwise the `surface` tag decides, and without one the way type does (roads paved, tracks gravel, both marked "assumed"). Each tag with an ordered scale (`smoothness`, `tracktype`, `sac_scale`, `mtb:scale`, `mtb:scale:imba`) is compared with the rider's limit; a range such as `1-2` counts at its hardest grade, and a value the tool cannot read is listed as unrecognized rather than passed. Steps, no-bike or private access, sand and mud are flagged whatever the scale limits are.
- **Integrity.** Both routes are projected to meters and sampled every 10 m, and a grid index over each route's segments gives the distance from every sample to the other route, with the same result as a brute-force search. Runs of samples farther than the threshold, if longer than 100 m, are reported in both directions.
- **Shape.** A sample counts as retraced if another part of the route passes within 30 m in the opposite direction, at least 300 m away along the route. A route is closed when its start and end are within 200 m of each other and within a fifth of its length, so a short straight track is not mistaken for a loop. A route with 75% or more retraced is an out-and-back. A closed route with 15% or less is a loop, and a closed route in between is a lollipop. Anything else is point-to-point.

## Design decisions

- **Smooth, then count with hysteresis, instead of summing every rise.** Point-to-point sums count noise as climbing: on the noisy example loop they give 2,044 ft against a true 1,502 ft. The smoothed count gives 1,506 ft. The trade-off is that real rollers under 3 m are ignored, and the steepest-grade figures are slightly softened.
- **A two-term linear pace model.** Each coefficient means something (minutes per flat mile, minutes per 100 ft), a dozen rides are enough to fit it, and leave-one-out error has a closed form. The trade-off is that it ignores surface, stops, wind and fatigue, and it treats a steep wall like a gentle drag with the same climbing.
- **Report what the tags say, and say what is missing.** Untagged distance is reported as unknown, never as fine, and inferred classes are labeled "assumed". The trade-off is that a sparsely tagged route gets a weak screen, and the output says so.
- **Compare the shapes, not the lengths.** In the example, the routed version is only 0.5% longer, yet it leaves the plan for 1.30 mi and skips the flagged stretch. A length check alone would pass it. The trade-off is that two parallel roads closer than the threshold (50 m by default) look like the same road.
- **Let a router find the roads, and keep the judgment local.** `find` does not search the map itself; it asks BRouter, which already knows the road network, elevation and way tags, for one ride per direction, then applies the same screen and measurements as every other command. The trade-off is that the rides are only as varied as eight or sixteen directions make them, and a waypoint on a dead-end road adds a spur ridden both ways (the `twice` column shows it).
- **A ranking you can read.** Rides are sorted by a short list of rules in a fixed order rather than a weighted score, so the output can say exactly why one ride is above another. The trade-off is that a large difference lower in the list never outweighs a small one higher up, which is why surface shares are compared in 5% steps.
- **Standard library only, and the network only in `find`.** The tool runs on Python 3.9 to 3.13 with nothing to install. Every other command works offline and never sends a route anywhere; `find` sends only its waypoints, the profile name and its own name and version, to the one server it is given. It ignores proxy settings, never follows a redirect, waits a second between requests and stops at 20 by default. The trade-off is that the other commands have no map view and no elevation lookup.
- **Synthetic examples generated in code.** The generator knows the truth (the noise-free profile and the pace coefficients), so the tests can check results against it. The trade-off is that the examples are tidier than real recorded tracks, which have gaps, spikes and sparse tagging.

## How I know it works

`python3 -m unittest discover -s tests -v` runs 211 tests. They pass on Python 3.9 and 3.13, and CI runs them on 3.10 and 3.13. They cover:

- **Parsing.** GPX 1.0 and 1.1, with or without a namespace, in UTF-8 or UTF-16, routes and tracks, way tags carried forward, and BRouter-style messages. Hostile or broken input is refused with a clear error: XML entity bombs (in UTF-16 too), any DTD, GPS glitches, over-long routes, deeply nested JSON, numbers over 1,000 characters (on every Python version), routes so near a pole that the flat map they are measured on is too long, devices and named pipes.
- **Elevation.** Hysteresis on known profiles, including a small dip before the first climb, the noise rejection on the example loop (within 2% of the true climb), climb detection with short and long breaks, and grade bins.
- **Pace.** Exact recovery on noise-free rides, leave-one-out residuals checked against explicit refits, refusal of fits that cannot separate distance from climbing, CSV errors that name the row, and model files with NaN or impossible values rejected.
- **Screening.** Every limit rule, including access tags and `mtb:scale` ranges, the class table, merging of flagged stretches and the expected flags on both examples.
- **Comparison and shape.** The grid search checked against brute force on random points, two 200 km routes 3 km apart compared in under five seconds, a known detour located to within 15 m, length tolerance, and all four route shapes, including a short straight track that is not a loop.
- **Search.** The tests run `find` against a stand-in BRouter server in [tests/fake_brouter.py](tests/fake_brouter.py), whose roads are a known amount longer than a straight line and whose way tags depend on the direction (one side has a trail above the default limit). They check the square and turnaround geometry, that a ride off the target is asked again and lands within 3% of it, the request limit, that flagged rides rank last and the preferred surface first, that a repeated ride is listed once, that a bad answer (an error, plain text, broken JSON, a route 50 km away, one far too long or with too many points) skips only its direction, that an unreachable or busy server or three identical failures in a row stop the search and a server that drops part-way keeps what came back, that tags with control characters are cleaned before they are printed or saved, that the check for repeats stays within its work limit on rides made of many tiny laps, that settings are checked before the first request, that ride files are replaced only with `--force`, and that saved GPX files carry their way tags into `report`. The HTTP client is tested against a server on 127.0.0.1: answers, error messages, refused redirects, ignored proxy settings, oversized answers, a slow answer cut off at the deadline and non-HTTP addresses. No test uses the internet.
- **CLI.** Every command in `examples/output.txt` is run again, and its output and exit code must match; regenerated example files and the charts in `docs/images` must match the committed ones. User mistakes and internal errors give one-line errors with no traceback, and control and invisible characters from a file (escape sequences, bidirectional marks, zero-width characters, line separators) are never printed to the terminal.

Measured on the examples, with the command that reproduces each number:

| What | Result | Command |
| --- | --- | --- |
| Climbing of the noisy loop (true 1,502 ft) | raw 2,044 ft, smoothed 1,506 ft | `analyze examples/example-loop.gpx` |
| Climbing of the noisy out-and-back (true 669 ft) | raw 1,088 ft, smoothed 664 ft | `analyze examples/example-out-and-back.gpx` |
| Pace fit on 12 generated rides (true a = 5.0, b = 2.5) | a = 5.04 (standard error 0.16), b = 2.40 (standard error 0.25) | `fit examples/reference-rides.csv` |
| Leave-one-out error of that fit | RMSE 6.9 min; RMS relative error 4.4% | `fit examples/reference-rides.csv` |

Each command is run as `python3 -m route_planner <command>`. The true climbing figures come from the noise-free profiles and are printed by `python3 -m route_planner demo-files <folder>`, which writes the example files into a new or empty folder.

## Limits

- **`find` is as good as the router and the map.** BRouter's profiles decide which roads a ride uses, and its answer is screened with the same way tags as any other route, so missing or wrong tags pass through. Lengths are approximate: a ride more than 15% off the target (by default) is still listed, marked `*`, below every unflagged ride of the right length. Climbing is measured but not targeted. `find` does not use a proxy, so it needs a direct connection to the server. The start point and waypoints go to the server, so a search reveals roughly where it starts; for anything automated or private, run your own BRouter server and give it with `--server-base`.
- **Way tags can be missing, out of date or wrong**, and difficulty scales such as `mtb:scale` are one mapper's judgment. A clean screen means only that nothing in the tags was above the limits. BRouter's data keeps only the tags in its own lookup table, so a tag it drops cannot be screened. Check a ride heatmap, recent trip reports or local knowledge before riding an unfamiliar stretch.
- **The pace model predicts moving time only**, without stops, weather, surface, group pace or fatigue. Reference rides should have their climbing measured the same way as the route's (running their GPX files through `analyze` is the most consistent option). Fewer than six rides gives a rough error estimate, and the band is a typical error, not a confidence interval.
- **Elevation comes from the file.** Planned routes take it from a terrain model and recorded rides from GPS or a barometer, and the two can disagree by more than the smoothing removes.
- **The comparison is geometric.** Roads closer together than the threshold are not told apart, stretches shorter than 100 m are ignored, and a route that repeats a short circuit many times is slow to compare: the time grows with the square of the laps (150 laps of a 1 km circuit take about 15 seconds). The shape check caps its work and stays fast.
- **The shape thresholds are heuristics** (a gap between start and end of up to 200 m, and no more than a fifth of the length, counts as closed, with a 30 m retrace radius). Laps ridden twice in the same direction are not detected.
- **The links follow the brouter-web and BRouter server URL formats as documented in their source.** The tests check the text they build, not the live sites.
- **Inputs have hard limits:** files up to 50 MB, routes up to 1,000 km (and up to 2,000 km on the flat map the comparison and shape check use, which only a route near a pole exceeds), no jump over 50 km between consecutive points (a GPS glitch to remove by hand), numbers in JSON files up to 1,000 characters; elevations outside -500 to 9,000 m are treated as missing.
- **Distances assume a spherical Earth.** A jittery recorded track reads slightly long, while planned routes are not affected. Output is in miles and feet, with kilometers for the total distance.

## Where to look first

- [route_planner/search.py](route_planner/search.py): waypoints for each direction, the detour factor, the HTTP client, the limits on answers and the ranking.
- [route_planner/elevation.py](route_planner/elevation.py): resampling, the hysteresis filter and climb detection.
- [route_planner/pace.py](route_planner/pace.py): the least-squares fit with closed-form leave-one-out errors.
- [route_planner/compare.py](route_planner/compare.py): the grid index, off-track stretches and route shape.
- [route_planner/surface.py](route_planner/surface.py): surface classes and the limit rules.
- [route_planner/synthetic.py](route_planner/synthetic.py): how the example routes and rides are generated, and what the truth is.
- [tests/test_cli.py](tests/test_cli.py): re-runs every recorded example command.

## Credits

Designed by me, built with Claude Code.

More projects: [github.com/peter-weiss-ai](https://github.com/peter-weiss-ai).

## License

MIT, see [LICENSE](LICENSE).
