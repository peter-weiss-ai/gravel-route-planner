# Demo

A search for gravel loops around a start point, then one loop checked three ways: climbing counted after the elevation is smoothed, moving time predicted from past rides, and what the router left out. The search is a real run against the public BRouter server; the charts use a generated example loop and 12 rides with known true values.

## 1. Find rides around a start point

![The top five gravel loops of about 30 miles that find returned for one start point in Emporia, Kansas, drawn on an OpenStreetMap map, one color per ride, with each ride's distance, gravel share and climbing](images/find.png)

`find` asks a BRouter server for a ride in each of eight directions, measures and screens every answer, and ranks them: nothing flagged first, then the right length, then the most gravel. This run took 8 requests and about 20 seconds. The listing it printed (a brouter-web link for each ride and the ranking rules follow it):

```
python3 -m route_planner find --near 38.4033,-96.1930 --miles 30 --rides examples/reference-rides.csv --top 8 --save-dir rides
```

```text
Gravel loops of about 30.0 mi (48.3 km) from 38.40330,-96.19300
  8 directions, 8 requests to https://brouter.de/brouter (profile gravel)
  limits: mtb:scale up to 1, mtb:scale:imba up to 1, smoothness no worse than bad, tracktype up to grade4, sac_scale up to hiking, no steps, no access=no/private, no bicycle=no/private/dismount, no sand or mud

   #  dir  distance  climbing  gravel  paved  trail  untagged  shape          twice  flagged   time
   1  S     30.6 mi    625 ft     81%    19%     0%        0%  lollipop         20%  none      2:49
   2  SE    31.3 mi    522 ft     69%    31%     0%        0%  lollipop         17%  none      2:50
   3  NE    26.0 mi    576 ft     62%    38%     0%        0%  loop              3%  none      2:25
   4  W     34.2 mi    752 ft     62%    38%     0%        0%  loop              6%  none      3:10
   5  N     32.4 mi    742 ft     62%    38%     0%        0%  lollipop         21%  none      3:01
   6  NW    25.5 mi    524 ft     62%    38%     0%        0%  lollipop         25%  none      2:21
   7  E     33.2 mi    735 ft     61%    39%     0%        0%  lollipop         33%  none      3:05
   8  SW    27.4 mi    491 ft     58%    41%     0%        0%  loop             11%  none      2:30
  twice: share of the distance ridden both ways; time: predicted moving time (h:mm)
```

Every ride is within 15% of 30 miles and none has a stretch above the default limits. Five of the eight are lollipops: part of the ride is covered both ways, such as a spur to a waypoint on a dead-end road, and the `twice` column shows how much. `--kind road`, `--kind trail` and `--shape out-and-back` search for other kinds of ride the same way, and `--save-dir` writes each listed ride as a GPX file that `report` and `compare` read. The map's rides are the saved files, drawn on OpenStreetMap.

*Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright). Routing: [BRouter](https://brouter.de/).*

## 2. Plan a loop and open it in brouter-web

![brouter-web showing a 42.9 km demo loop on an OpenStreetMap map near Emporia, Kansas, with the route's distance, travel time and climbing below the map](images/map.png)

`link` turns waypoints into a brouter-web link, where the route can be viewed and edited on the map. The loop was drawn with:

```
python3 -m route_planner link --point 38.4033,-96.1930 --point 38.5065,-96.2615 --point 38.4930,-96.1300 --point 38.4033,-96.1930
```

*Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright). Viewer: [brouter-web](https://brouter.de/brouter-web/).*

## 3. Smooth the elevation before counting climbing

![Elevation profile of the synthetic example loop: raw noisy points, the smoothed profile and the true profile, with a zoom on a flat stretch and the climbing counted along the loop](images/elevation.svg)

Every elevation in the example loop carries up to 1 m of noise, and summing every rise counts that noise as climbing: 2,044 ft, while the smoothed count gives 1,506 ft against a true 1,502 ft.

## 4. Predict moving time from your own rides

![Predicted against actual moving time for 12 generated rides, and each ride's error when it is left out of the fit](images/pace.svg)

`fit` learns minutes per flat mile and minutes per 100 ft climbed from past rides. On 12 generated rides it finds both terms within one standard error of the true values, and when each ride is predicted from a fit to the other 11 (leave-one-out), the typical miss is 4.4% of ride time.

## 5. Check what the router changed

![Plan view of the example loop and its routed version, with the 1.30 mi stretch of the plan that the routed version does not follow highlighted](images/compare.svg)

A routing engine turns a plan into a file to ride, and it can quietly go round a section on the way. Here the routed file is only 0.5% longer than the plan, but `compare` finds that it leaves out 1.30 mi of the plan, including the one stretch flagged as too rough.

## Run it yourself

Charts 3 to 5 come from the synthetic files in [examples/](../examples/README.md), and `python3 docs/make_demo_images.py` redraws them. From a clone of this repository (Python 3.9 to 3.13, nothing to install):

```
python3 -m route_planner report examples/example-loop.gpx --rides examples/reference-rides.csv
python3 -m route_planner compare examples/example-loop.gpx examples/example-loop-routed.geojson
```
