# Demo

One loop, planned on a map and then checked three ways: climbing counted after the elevation is smoothed, moving time predicted from past rides, and what the router left out. The map shows a loop drawn only for this page; the charts use a synthetic example loop and 12 invented rides.

## 1. Plan a loop and open it in brouter-web

![brouter-web showing a 42.9 km demo loop on an OpenStreetMap map near Emporia, Kansas, with the route's distance, travel time and climbing below the map](images/map.png)

`link` turns waypoints into a brouter-web link, where the route can be viewed and edited on the map. This demo loop near Emporia, Kansas was drawn for this walkthrough with:

```
python3 -m route_planner link --point 38.4033,-96.1930 --point 38.5065,-96.2615 --point 38.4930,-96.1300 --point 38.4033,-96.1930
```

*Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright). Viewer: [brouter-web](https://brouter.de/brouter-web/).*

## 2. Smooth the elevation before counting climbing

![Elevation profile of the synthetic example loop: raw noisy points, the smoothed profile and the true profile, with a zoom on a flat stretch and the climbing counted along the loop](images/elevation.svg)

Every elevation in the example loop carries up to 1 m of noise, and summing every rise counts that noise as climbing: 2,044 ft, while the smoothed count gives 1,506 ft against a true 1,502 ft.

## 3. Predict moving time from your own rides

![Predicted against actual moving time for 12 invented rides, and each ride's error when it is left out of the fit](images/pace.svg)

`fit` learns minutes per flat mile and minutes per 100 ft climbed from past rides. On 12 invented rides it finds both terms within one standard error of the true values, and when each ride is predicted from a fit to the other 11 (leave-one-out), the typical miss is 4.4% of ride time.

## 4. Check what the router changed

![Plan view of the example loop and its routed version, with the 1.30 mi stretch of the plan that the routed version does not follow highlighted](images/compare.svg)

A routing engine turns a plan into a file to ride, and it can quietly go round a section on the way. Here the routed file is only 0.5% longer than the plan, but `compare` finds that it leaves out 1.30 mi of the plan, including the one stretch flagged as too rough.

## Run it yourself

Charts 2 to 4 come from the synthetic files in [examples/](../examples/README.md), and `python3 docs/make_demo_images.py` redraws them. From a clone of this repository (Python 3.9 to 3.13, nothing to install):

```
python3 -m route_planner report examples/example-loop.gpx --rides examples/reference-rides.csv
python3 -m route_planner compare examples/example-loop.gpx examples/example-loop-routed.geojson
```
